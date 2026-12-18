import CryptoKit
import Foundation
import XCTest

/// Away chat's Tor library, DomovoiTor.xcframework (built from the
/// repository's native/domovoi-tor crate by its build-ios.sh). Git holds
/// only ios/Vendor/domovoi-tor's SHA256SUMS, BUILD-INFO.txt and
/// Package.swift: SwiftPM downloads the zip from the domovoi-models release
/// and checks it against the package's checksum. Here: SHA256SUMS records
/// every file and the zip, the package asks for exactly that zip from this
/// Arti's release; and, where the xcframework SwiftPM unpacked (or a local
/// build) is on this Mac, its files are the recorded ones, there is a slice
/// for the iPhone and one for the Simulator, each library has the three C
/// calls `DomovoiTorEngine` makes, the header is the crate's, and no build
/// machine's path is in them. The iPhone twin of Android's
/// `NativeTorLibraryTest`; it reads files, so it runs on the Mac too.
final class DomovoiTorLibraryTests: XCTestCase {

    private static let repo: URL = {
        var url = URL(fileURLWithPath: #filePath)
        for _ in 0..<6 { url = url.deletingLastPathComponent() }
        return url
    }()
    private static let vendor = repo.appendingPathComponent("ios/Vendor/domovoi-tor")

    private static let files = [
        "DomovoiTor.xcframework/Info.plist",
        "DomovoiTor.xcframework/ios-arm64/Headers/domovoi_tor.h",
        "DomovoiTor.xcframework/ios-arm64/Headers/domovoi_tor_pq.h",
        "DomovoiTor.xcframework/ios-arm64/Headers/module.modulemap",
        "DomovoiTor.xcframework/ios-arm64/libdomovoi_tor.a",
        "DomovoiTor.xcframework/ios-arm64_x86_64-simulator/Headers/domovoi_tor.h",
        "DomovoiTor.xcframework/ios-arm64_x86_64-simulator/Headers/domovoi_tor_pq.h",
        "DomovoiTor.xcframework/ios-arm64_x86_64-simulator/Headers/module.modulemap",
        "DomovoiTor.xcframework/ios-arm64_x86_64-simulator/libdomovoi_tor.a",
    ]

    private func sums() throws -> [String: String] {
        let text = try String(contentsOf: Self.vendor.appendingPathComponent("SHA256SUMS"), encoding: .utf8)
        var out: [String: String] = [:]
        for line in text.split(separator: "\n") where !line.isEmpty {
            let parts = line.components(separatedBy: "  ")
            XCTAssertEqual(parts.count, 2, String(line))
            out[parts[1]] = parts[0]
        }
        return out
    }

    private func value(_ key: String, in text: String) -> String? {
        text.split(separator: "\n").first { $0.hasPrefix(key) }.map { String($0.dropFirst(key.count)) }
    }

    func testSha256SumsRecordsEveryFileAndTheZip() throws {
        let sums = try sums()
        XCTAssertEqual(Set(sums.keys), Set(Self.files + ["DomovoiTor.xcframework.zip"]))
        for (path, sum) in sums {
            XCTAssertNotNil(sum.range(of: "^[0-9a-f]{64}$", options: .regularExpression), path)
        }
    }

    /// The package downloads the recorded zip, from the release named for the
    /// Arti that built it (BUILD-INFO.txt, the crate's Cargo.lock), with an
    /// optional suffix for a rebuild on the same Arti (`-pq1`): the same rule
    /// as release-assets.sh and the SBOM.
    func testThePackageFetchesTheRecordedZipFromThisArtisRelease() throws {
        let manifest = try String(contentsOf: Self.vendor.appendingPathComponent("Package.swift"), encoding: .utf8)
        let zip = try XCTUnwrap(try sums()["DomovoiTor.xcframework.zip"])
        XCTAssertTrue(manifest.contains("let checksum = \"\(zip)\""), "Package.swift's checksum is not SHA256SUMS' zip")
        let info = try String(contentsOf: Self.vendor.appendingPathComponent("BUILD-INFO.txt"), encoding: .utf8)
        let arti = try XCTUnwrap(value("arti-client: ", in: info))
        let lock = try String(contentsOf: Self.repo.appendingPathComponent("native/domovoi-tor/Cargo.lock"), encoding: .utf8)
        XCTAssertTrue(lock.contains("name = \"arti-client\"\nversion = \"\(arti)\""), "BUILD-INFO.txt's Arti is not Cargo.lock's")
        let prefix = "let release = \"https://github.com/coders-farm-official/domovoi-models/releases/download/domovoi-tor-arti-"
        let line = try XCTUnwrap(manifest.split(separator: "\n").first { $0.hasPrefix(prefix) }, "Package.swift has no release line")
        let tag = String(line.dropFirst(prefix.count).dropLast())
        XCTAssertTrue(line.hasSuffix("\""), String(line))
        XCTAssertNotNil(tag.range(of: "^\(NSRegularExpression.escapedPattern(for: arti))(-[a-z0-9]+)?$", options: .regularExpression),
                        "release tag domovoi-tor-arti-\(tag) is not for Arti \(arti)")
    }

    /// The xcframework on this Mac: the one `DOMOVOI_TOR_XCFRAMEWORK` names
    /// (an unzipped one), the one SwiftPM unpacked for this package, or a
    /// local build-ios.sh's.
    private func xcframework() throws -> URL {
        var candidates: [URL] = []
        if let local = ProcessInfo.processInfo.environment["DOMOVOI_TOR_XCFRAMEWORK"], local.hasSuffix(".xcframework") {
            candidates.append(URL(fileURLWithPath: local, relativeTo: Self.vendor).standardizedFileURL)
        }
        let kit = Self.repo.appendingPathComponent("ios/Packages/DomovoiKit")
        candidates.append(kit.appendingPathComponent(".build/artifacts/domovoi-tor/DomovoiTor/DomovoiTor.xcframework"))
        candidates.append(Self.repo.appendingPathComponent("native/domovoi-tor/target/ios/DomovoiTor.xcframework"))
        guard let found = candidates.first(where: { FileManager.default.fileExists(atPath: $0.appendingPathComponent("Info.plist").path) }) else {
            throw XCTSkip("DomovoiTor.xcframework isn't on this Mac (SwiftPM hasn't fetched it, no local build): "
                + "the app's build fetches and checks it")
        }
        return found.deletingLastPathComponent()
    }

    func testEveryFileIsTheRecordedOne() throws {
        let base = try xcframework()
        let sums = try sums()
        for path in Self.files {
            let data = try Data(contentsOf: base.appendingPathComponent(path))
            let got = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
            XCTAssertEqual(got, sums[path], path)
        }
    }

    func testTheHeaderIsTheCratesAndTheModuleIsDomovoiTorFFI() throws {
        let base = try xcframework()
        let header = try Data(contentsOf: Self.repo.appendingPathComponent("native/domovoi-tor/include/domovoi_tor.h"))
        let pqHeader = try Data(contentsOf: Self.repo.appendingPathComponent("native/domovoi-tor/include/domovoi_tor_pq.h"))
        for slice in ["ios-arm64", "ios-arm64_x86_64-simulator"] {
            let headers = base.appendingPathComponent("DomovoiTor.xcframework/\(slice)/Headers")
            XCTAssertEqual(try Data(contentsOf: headers.appendingPathComponent("domovoi_tor.h")), header, slice)
            XCTAssertEqual(try Data(contentsOf: headers.appendingPathComponent("domovoi_tor_pq.h")), pqHeader, slice)
            let map = try String(contentsOf: headers.appendingPathComponent("module.modulemap"), encoding: .utf8)
            XCTAssertTrue(map.contains("module DomovoiTorFFI"), slice)
        }
        let text = String(decoding: header, as: UTF8.self)
        for call in ["int32_t dtor_start(", "int32_t dtor_open(", "void dtor_stop("] {
            XCTAssertTrue(text.contains(call), call)
        }
    }

    /// Mach-O static libraries for iOS: the iPhone's one arm64 slice, the
    /// Simulator's arm64 and x86_64 in one fat file; each has the three C
    /// calls, and no path from the machine that built it.
    func testEachLibraryHasTheCCallsAndNoBuildPaths() throws {
        let base = try xcframework()
        let plist = try String(contentsOf: base.appendingPathComponent("DomovoiTor.xcframework/Info.plist"), encoding: .utf8)
        XCTAssertTrue(plist.contains("<string>ios-arm64</string>"))
        XCTAssertTrue(plist.contains("<string>ios-arm64_x86_64-simulator</string>"))
        for (slice, fat) in [("ios-arm64", false), ("ios-arm64_x86_64-simulator", true)] {
            let data = try Data(contentsOf: base.appendingPathComponent("DomovoiTor.xcframework/\(slice)/libdomovoi_tor.a"))
            if fat {
                XCTAssertEqual(Array(data.prefix(4)), [0xCA, 0xFE, 0xBA, 0xBE], "\(slice): a fat file")
            } else {
                XCTAssertEqual(String(decoding: data.prefix(8), as: UTF8.self), "!<arch>\n", "\(slice): an ar archive")
            }
            for symbol in ["_dtor_start", "_dtor_open", "_dtor_stop"] {
                XCTAssertNotNil(data.range(of: Data(symbol.utf8)), "\(slice): \(symbol)")
            }
            for path in ["/Users/", "/home/runner", ".cargo/registry", "/private/var/folders"] {
                XCTAssertNil(data.range(of: Data(path.utf8)), "\(slice): \(path)")
            }
        }
    }
}
