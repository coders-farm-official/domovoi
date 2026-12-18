// swift-tools-version:6.0
import PackageDescription
import class Foundation.ProcessInfo

// Calls from away's native library for the iPhone: the direct link
// (UDX + secret-stream's Noise XX with the call's psk, as the house's
// fast-transfer helper runs it) and the call codec (libopus 1.5.2), from the
// repository's native/domovoi-calls. `DomovoiCalls.xcframework` is what its
// build-ios.sh builds (static libraries for the iPhone and the Simulator,
// with its C header as the module `DomovoiCallsFFI`). It isn't in git:
// SwiftPM (Xcode, xcodebuild, `swift build`) downloads the zip
// build-ios.sh made from the release below and checks it against
// `checksum` (the `DomovoiCalls.xcframework.zip` line of SHA256SUMS beside
// this file). A different file fails the build. SHA256SUMS and
// BUILD-INFO.txt say which bytes and what built them.
//
// Published: domovoi-calls-1.0.3 (native/domovoi-calls/README.md,
// "Releases"; staged, and not to be merged before the owner publishes it), so
// `published` is true and every build fetches it. DOMOVOI_CALLS_XCFRAMEWORK names a local build
// instead (Debug only; offline, or testing a new build):
//
//   export DOMOVOI_CALLS_XCFRAMEWORK=../../../native/domovoi-calls/target/ios/DomovoiCalls.xcframework.zip
//
// (relative to this folder; build-ios.sh writes it there). SwiftPM doesn't
// check a local file's checksum; build-ios.sh holds a build to SHA256SUMS.
// A new version: `published` goes back to false (the package is then an
// empty stand-in module, Unpublished/, and `canImport(DomovoiCallsFFI)` is
// false) until its release is published; set it to true in the same change
// that names that release, so a build never fetches one that isn't there.
let release = "https://github.com/coders-farm-official/domovoi-models/releases/download/domovoi-calls-1.0.3"
let checksum = "95afecae15e023bb9683f53ae4e9394b692d3e5d46ae854f6b20a2506172fe4c"
let published = true

let calls: Target
if let local = ProcessInfo.processInfo.environment["DOMOVOI_CALLS_XCFRAMEWORK"], !local.isEmpty {
    calls = .binaryTarget(name: "DomovoiCalls", path: local)
} else if published {
    calls = .binaryTarget(name: "DomovoiCalls", url: "\(release)/DomovoiCalls.xcframework.zip", checksum: checksum)
} else {
    calls = .target(name: "DomovoiCalls", path: "Unpublished")
}

let package = Package(
    name: "domovoi-calls",
    platforms: [.iOS(.v18)],
    products: [
        .library(name: "DomovoiCalls", targets: ["DomovoiCalls"]),
    ],
    targets: [calls]
)
