import CoreImage
import Foundation
import ImageIO
import UniformTypeIdentifiers

/// The JPEG copy of a HEIC, HEIF or ProRAW photo, and the one JPEG an edit is
/// sent as (HEIC-ON-PHONE §2, owner-answered in core-0233).
///
/// * **Decoded with ImageIO**: the primary image, as a thumbnail with the
///   orientation applied (`CreateThumbnailWithTransform`) and the long edge at
///   most 4096 px (`ThumbnailMaxPixelSize`, never enlarged), so the source's
///   megapixels don't decide the memory. `ShouldCache: false` keeps ImageIO
///   from holding a second decoded copy.
/// * **Written with `CGImageDestinationAddImage`**, not `AddImageFromSource`,
///   with an allowlisted property set (``PhoneBackupRules/copyProperties(from:quality:)``):
///   dates, camera and the GPS block, orientation 1. Quality 0.85.
/// * **sRGB**: the pixels are drawn into an sRGB context unless they are
///   already sRGB, so the copy looks the same in every viewer. The Display P3
///   original is kept as it is.
/// * **ProRAW**: ImageIO first. If it can't render the DNG, `CIRAWFilter`
///   (Apple's RAW decoder) at the same size. Neither has been tried on a real
///   ProRAW file: the test iPhone 14 can't shoot one (see the report).
/// * **One at a time, inside an `autoreleasepool`**: the caller holds the
///   engine's conversion gate; the pool drains ImageIO's buffers per photo.
public enum PhoneBackupJpeg {

    public enum Failure: Error, Equatable, Sendable {
        /// ImageIO couldn't open it at all.
        case unreadable
        /// It opened, but no image came out (a damaged file).
        case damaged
        /// The JPEG couldn't be written.
        case cantWrite

        /// The ledger's word for it (`failed:<reason>`).
        public var reason: String {
            switch self {
            case .unreadable: return "unreadable"
            case .damaged: return "damaged"
            case .cantWrite: return "cant_write"
            }
        }
    }

    /// `tmp/heic-jpeg/`: at most two copies at a time live here, each deleted
    /// once the house has it (or anything fails), and the folder is emptied
    /// at the start of every run.
    public static let folderName = "heic-jpeg"

    public static func tempDirectory() throws -> URL {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(folderName, isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    /// Empty the folder: what a stopped or killed run left behind.
    public static func clearTemp() {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(folderName, isDirectory: true)
        guard let names = try? FileManager.default.contentsOfDirectory(atPath: dir.path) else { return }
        for name in names { try? FileManager.default.removeItem(at: dir.appendingPathComponent(name)) }
    }

    /// A fresh file name in the folder.
    public static func newTempFile() throws -> URL {
        try tempDirectory().appendingPathComponent(UUID().uuidString + ".jpg")
    }

    /// Write the JPEG copy of `source` to `destination`.
    public static func makeCopy(
        of source: URL,
        plan: PhoneBackupRules.CopyPlan,
        to destination: URL,
        quality: Double = PhoneBackupRules.copyQuality
    ) throws {
        try autoreleasepool {
            let options = [kCGImageSourceShouldCache: false] as CFDictionary
            guard let src = CGImageSourceCreateWithURL(source as CFURL, options) else { throw Failure.unreadable }
            guard CGImageSourceGetCount(src) > 0 else { throw Failure.damaged }
            let index = CGImageSourceGetPrimaryImageIndex(src)
            let properties = (CGImageSourceCopyPropertiesAtIndex(src, index, nil) as? [String: Any]) ?? [:]
            let width = (properties[kCGImagePropertyPixelWidth as String] as? NSNumber)?.intValue ?? 0
            let height = (properties[kCGImagePropertyPixelHeight as String] as? NSNumber)?.intValue ?? 0
            let edge = PhoneBackupRules.copyEdge(width: width, height: height)
            let thumb: [CFString: Any] = [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceCreateThumbnailWithTransform: true,
                kCGImageSourceThumbnailMaxPixelSize: edge,
                kCGImageSourceShouldCacheImmediately: true,
            ]
            var image = CGImageSourceCreateThumbnailAtIndex(src, index, thumb as CFDictionary)
            if image == nil, plan == .proRaw {
                image = rawFallback(source, edge: edge)
            }
            guard let image else { throw Failure.damaged }
            guard let srgb = inSRGB(image) else { throw Failure.cantWrite }
            try? FileManager.default.removeItem(at: destination)
            guard let out = CGImageDestinationCreateWithURL(
                destination as CFURL, UTType.jpeg.identifier as CFString, 1, nil
            ) else { throw Failure.cantWrite }
            let written = PhoneBackupRules.copyProperties(from: properties, quality: quality)
            CGImageDestinationAddImage(out, srgb, written as CFDictionary)
            guard CGImageDestinationFinalize(out) else {
                try? FileManager.default.removeItem(at: destination)
                throw Failure.cantWrite
            }
        }
    }

    /// `CIRAWFilter`, for a ProRAW DNG ImageIO couldn't render: scaled so the
    /// long edge is `edge`, orientation applied (the filter's default), sRGB.
    static func rawFallback(_ url: URL, edge: Int) -> CGImage? {
        guard let filter = CIRAWFilter(imageURL: url) else { return nil }
        let native = filter.nativeSize
        let long = max(native.width, native.height)
        if long > 0 { filter.scaleFactor = Float(min(1, CGFloat(edge) / long)) }
        guard let output = filter.outputImage,
              let srgb = CGColorSpace(name: CGColorSpace.sRGB) else { return nil }
        let context = CIContext(options: [.cacheIntermediates: false])
        return context.createCGImage(output, from: output.extent, format: .RGBA8, colorSpace: srgb)
    }

    /// The image in 8-bit sRGB: as it is when it already is, else drawn into
    /// an sRGB context (which converts the colours).
    static func inSRGB(_ image: CGImage) -> CGImage? {
        guard let srgb = CGColorSpace(name: CGColorSpace.sRGB) else { return nil }
        if image.colorSpace?.name == CGColorSpace.sRGB, image.bitsPerComponent == 8 { return image }
        guard let context = CGContext(
            data: nil, width: image.width, height: image.height, bitsPerComponent: 8, bytesPerRow: 0,
            space: srgb, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue
        ) else { return nil }
        context.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height))
        return context.makeImage()
    }
}
