// swift-tools-version:6.0
import PackageDescription
import class Foundation.ProcessInfo

// Away chat's Tor for the iPhone: Arti (the Tor Project's Tor in Rust, MIT OR
// Apache-2.0) as an embedded onion client, from the repository's
// native/domovoi-tor crate. `DomovoiTor.xcframework` is what that crate's
// build-ios.sh builds (static libraries for the iPhone and the Simulator,
// with its C header as the module `DomovoiTorFFI`). It isn't in git: SwiftPM
// (Xcode, xcodebuild, `swift build`) downloads the zip build-ios.sh made
// from the release below and checks it against `checksum` (SwiftPM's
// SHA-256 of the zip, the `DomovoiTor.xcframework.zip` line of SHA256SUMS
// beside this file). A different file fails the build. SHA256SUMS and
// BUILD-INFO.txt say which bytes and what built them. DomovoiKit links it
// on iOS only (`DomovoiTorEngine`); ios/Vendor/README.md says more.
let release = "https://github.com/coders-farm-official/domovoi-models/releases/download/domovoi-tor-arti-0.49.0-pq1"
let checksum = "d638c3f7f320ae4f73b32a3cc9e9cd01a5fa71f51519d435b4b5e536fa7350f4"

let tor: Target
if let local = ProcessInfo.processInfo.environment["DOMOVOI_TOR_XCFRAMEWORK"], !local.isEmpty {
    // A local build instead (build-ios.sh's zip or xcframework), e.g. before
    // a release is published: a path relative to this folder,
    // ../../../native/domovoi-tor/target/ios/DomovoiTor.xcframework.zip.
    // Not checked against `checksum`; DomovoiTorLibraryTests holds its files
    // to SHA256SUMS. Debug builds only: the app's "Check the Tor library"
    // build phase (ios/scripts/check-tor-binary.sh) fails a Release build
    // with this set, or whose linked libdomovoi_tor.a isn't SHA256SUMS's.
    tor = .binaryTarget(name: "DomovoiTor", path: local)
} else {
    tor = .binaryTarget(name: "DomovoiTor", url: "\(release)/DomovoiTor.xcframework.zip", checksum: checksum)
}

let package = Package(
    name: "domovoi-tor",
    platforms: [.iOS(.v18)],
    products: [
        .library(name: "DomovoiTor", targets: ["DomovoiTor"]),
    ],
    targets: [tor]
)
