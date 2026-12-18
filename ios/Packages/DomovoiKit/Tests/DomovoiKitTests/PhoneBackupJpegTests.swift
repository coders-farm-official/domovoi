import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers
import XCTest
@testable import DomovoiKit

/// The JPEG copy (HEIC-ON-PHONE T9, on the Simulator): upright, sRGB, at
/// most 4096 px, dates and GPS kept, nothing else, and a damaged file is a
/// failure rather than a crash. The HEIC fixture is made here with ImageIO.
final class PhoneBackupJpegTests: XCTestCase {

    private var dir: URL!

    override func setUpWithError() throws {
        dir = FileManager.default.temporaryDirectory.appendingPathComponent("pb-jpeg-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: dir)
    }

    /// A 40×20 picture, stored sideways: a red 10×10 block in its stored top
    /// left, blue elsewhere, in `space`.
    static func picture(width: Int = 40, height: Int = 20, space: CGColorSpace) -> CGImage {
        let ctx = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 0,
                            space: space, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
        ctx.setFillColor(CGColor(colorSpace: space, components: [0, 0, 1, 1])!)
        ctx.fill(CGRect(x: 0, y: 0, width: width, height: height))
        ctx.setFillColor(CGColor(colorSpace: space, components: [1, 0, 0, 1])!)
        ctx.fill(CGRect(x: 0, y: height - 10, width: 10, height: 10))
        return ctx.makeImage()!
    }

    nonisolated(unsafe) static let metadata: [String: Any] = [
        kCGImagePropertyOrientation as String: 6,
        kCGImagePropertyExifDictionary as String: [
            kCGImagePropertyExifDateTimeOriginal as String: "2024:05:01 10:00:00",
            kCGImagePropertyExifOffsetTimeOriginal as String: "+02:00",
            kCGImagePropertyExifUserComment as String: "not copied",
        ],
        kCGImagePropertyTIFFDictionary as String: [
            kCGImagePropertyTIFFMake as String: "Apple",
            kCGImagePropertyTIFFOrientation as String: 6,
            kCGImagePropertyTIFFSoftware as String: "not copied",
        ],
        kCGImagePropertyGPSDictionary as String: [
            kCGImagePropertyGPSLatitude as String: 51.5,
            kCGImagePropertyGPSLatitudeRef as String: "N",
        ],
    ]

    func write(_ image: CGImage, type: UTType, name: String, properties: [String: Any] = metadata) throws -> URL? {
        let url = dir.appendingPathComponent(name)
        guard let dest = CGImageDestinationCreateWithURL(url as CFURL, type.identifier as CFString, 1, nil) else { return nil }
        CGImageDestinationAddImage(dest, image, properties as CFDictionary)
        guard CGImageDestinationFinalize(dest) else { return nil }
        return url
    }

    func properties(_ url: URL) -> [String: Any] {
        let src = CGImageSourceCreateWithURL(url as CFURL, nil)!
        return CGImageSourceCopyPropertiesAtIndex(src, 0, nil) as! [String: Any]
    }

    func pixel(_ url: URL, x: Int, y: Int) -> (r: Int, g: Int, b: Int) {
        let src = CGImageSourceCreateWithURL(url as CFURL, nil)!
        let image = CGImageSourceCreateImageAtIndex(src, 0, nil)!
        var buf = [UInt8](repeating: 0, count: image.width * image.height * 4)
        let ctx = CGContext(data: &buf, width: image.width, height: image.height, bitsPerComponent: 8,
                            bytesPerRow: image.width * 4, space: CGColorSpace(name: CGColorSpace.sRGB)!,
                            bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
        ctx.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height))
        let i = (y * image.width + x) * 4
        return (Int(buf[i]), Int(buf[i + 1]), Int(buf[i + 2]))
    }

    /// Everything the copy promises, for one source file.
    func assertCopy(of source: URL, file: StaticString = #filePath, line: UInt = #line) throws {
        let out = dir.appendingPathComponent("out-\(UUID().uuidString).jpg")
        try PhoneBackupJpeg.makeCopy(of: source, plan: .heic, to: out)
        let head = try Data(contentsOf: out).prefix(64)
        XCTAssertEqual(ChatMorePicture.sniff(head), .jpeg, file: file, line: line)
        let p = properties(out)
        // Turned upright: 40×20 stored, orientation 6, is 20×40 to look at.
        XCTAssertEqual((p[kCGImagePropertyPixelWidth as String] as? NSNumber)?.intValue, 20, file: file, line: line)
        XCTAssertEqual((p[kCGImagePropertyPixelHeight as String] as? NSNumber)?.intValue, 40, file: file, line: line)
        XCTAssertEqual((p[kCGImagePropertyOrientation as String] as? NSNumber)?.intValue ?? 1, 1, file: file, line: line)
        // The stored top left is the shown top right.
        let topRight = pixel(out, x: 15, y: 4)
        XCTAssertGreaterThan(topRight.r, 150, "red at the top right: \(topRight)", file: file, line: line)
        XCTAssertLessThan(topRight.b, 100, file: file, line: line)
        let topLeft = pixel(out, x: 4, y: 4)
        XCTAssertGreaterThan(topLeft.b, 150, "blue at the top left: \(topLeft)", file: file, line: line)
        // sRGB.
        let profile = (p[kCGImagePropertyProfileName as String] as? String) ?? ""
        XCTAssertTrue(profile.contains("sRGB"), "profile: \(profile)", file: file, line: line)
        // The allowlist: date and GPS in, the rest out.
        let exif = p[kCGImagePropertyExifDictionary as String] as? [String: Any]
        XCTAssertEqual(exif?[kCGImagePropertyExifDateTimeOriginal as String] as? String, "2024:05:01 10:00:00", file: file, line: line)
        XCTAssertNil(exif?[kCGImagePropertyExifUserComment as String], file: file, line: line)
        let gps = p[kCGImagePropertyGPSDictionary as String] as? [String: Any]
        XCTAssertEqual((gps?[kCGImagePropertyGPSLatitude as String] as? NSNumber)?.doubleValue ?? 0, 51.5, accuracy: 0.001,
                       file: file, line: line)
        let tiff = p[kCGImagePropertyTIFFDictionary as String] as? [String: Any]
        XCTAssertEqual(tiff?[kCGImagePropertyTIFFMake as String] as? String, "Apple", file: file, line: line)
        XCTAssertNil(tiff?[kCGImagePropertyTIFFSoftware as String], file: file, line: line)
    }

    func testAHeicBecomesAnUprightSrgbJpegWithItsDateAndPlace() throws {
        let p3 = CGColorSpace(name: CGColorSpace.displayP3)!
        guard (CGImageDestinationCopyTypeIdentifiers() as? [String] ?? []).contains(UTType.heic.identifier),
              let heic = try write(Self.picture(space: p3), type: .heic, name: "IMG_1.HEIC")
        else { throw XCTSkip("this runtime has no HEIC encoder to make the fixture with") }
        XCTAssertEqual(ChatMorePicture.sniff(try Data(contentsOf: heic).prefix(64)), .heic)
        XCTAssertEqual(PhoneBackupRules.copyPlan(head: try Data(contentsOf: heic), uti: "public.heic", fromPhotoLibrary: true), .heic)
        try assertCopy(of: heic)
    }

    /// The same pipeline from a TIFF in Display P3, which every runtime can
    /// write: so the promises are checked even where HEIC can't be encoded.
    func testTheCopyRulesHoldForAnyPictureImageIOReads() throws {
        let p3 = CGColorSpace(name: CGColorSpace.displayP3)!
        let tiff = try XCTUnwrap(try write(Self.picture(space: p3), type: .tiff, name: "p3.tiff"))
        try assertCopy(of: tiff)
    }

    func testABigPictureComesDownTo4096OnItsLongEdge() throws {
        let srgb = CGColorSpace(name: CGColorSpace.sRGB)!
        let wide = try XCTUnwrap(try write(Self.picture(width: 5000, height: 60, space: srgb), type: .png, name: "wide.png",
                                           properties: [:]))
        let out = dir.appendingPathComponent("wide.jpg")
        try PhoneBackupJpeg.makeCopy(of: wide, plan: .heic, to: out)
        let p = properties(out)
        XCTAssertEqual((p[kCGImagePropertyPixelWidth as String] as? NSNumber)?.intValue, 4096)
        let small = try XCTUnwrap(try write(Self.picture(width: 300, height: 200, space: srgb), type: .png, name: "small.png",
                                            properties: [:]))
        let out2 = dir.appendingPathComponent("small.jpg")
        try PhoneBackupJpeg.makeCopy(of: small, plan: .heic, to: out2)
        XCTAssertEqual((properties(out2)[kCGImagePropertyPixelWidth as String] as? NSNumber)?.intValue, 300, "never enlarged")
    }

    func testADamagedFileFailsAndLeavesNothingBehind() throws {
        var bad = PhoneBackupRulesTests.heicHead()
        bad.append(Data(repeating: 0x55, count: 500))
        let url = dir.appendingPathComponent("broken.HEIC")
        try bad.write(to: url)
        let out = dir.appendingPathComponent("broken.jpg")
        XCTAssertThrowsError(try PhoneBackupJpeg.makeCopy(of: url, plan: .heic, to: out)) { error in
            XCTAssertNotNil(error as? PhoneBackupJpeg.Failure)
        }
        XCTAssertFalse(FileManager.default.fileExists(atPath: out.path))
        XCTAssertThrowsError(try PhoneBackupJpeg.makeCopy(of: dir.appendingPathComponent("missing.HEIC"), plan: .heic, to: out))
    }

    /// The ProRAW path with a file ImageIO can't render at all: the
    /// CIRAWFilter fallback is tried and fails cleanly. A real ProRAW DNG is
    /// not in this suite (the test iPhone 14 can't make one).
    func testAProRawImageIOCantReadFailsCleanlyAfterTheFallback() throws {
        var dng = PhoneBackupRulesTests.dngHead()
        dng.append(Data(repeating: 0, count: 200))
        let url = dir.appendingPathComponent("IMG_2.DNG")
        try dng.write(to: url)
        XCTAssertThrowsError(try PhoneBackupJpeg.makeCopy(of: url, plan: .proRaw, to: dir.appendingPathComponent("x.jpg")))
    }

    func testTheTempFolderIsEmptiedAtTheStartOfARun() throws {
        let one = try PhoneBackupJpeg.newTempFile()
        try Data("x".utf8).write(to: one)
        PhoneBackupJpeg.clearTemp()
        XCTAssertFalse(FileManager.default.fileExists(atPath: one.path))
    }
}
