// swift-tools-version:6.0
import PackageDescription

// The logic the app's screens sit on: the client's rules, pairing, identity,
// the protocol and the models. It has no UI, so its tests run on the Mac
// itself with `swift test` — fast, with nothing on screen and no Simulator
// (plan 5.1). macOS 15 is here only so those tests can run; the app ships for
// iOS 18 and up (owner answer Q1).
//
// It compiles and its tests run: `ios/scripts/pkgtest.sh` pushes the current
// commit to the Mac and runs `swift test` there, which is the loop every batch
// in this package works to.
//
// ## Its one dependency: ONNX Runtime (room mode, batch 2026-11-14)
//
// Microsoft's own Swift package at 1.24.2 (commit b7fb7f7d), VENDORED in
// ios/Vendor/onnxruntime-swift-package-manager: the GitHub repository
// (microsoft/onnxruntime-swift-package-manager) disappeared on 2026-11-17 and
// every fresh package resolve failed, so the tag's own files (MIT, LICENSE
// beside them; only its .github, .pipelines and .config folders left out) live
// here unchanged. Its `onnxruntime` product is
// the Objective-C API (`import OnnxRuntimeBindings`) over a binary target, the
// CocoaPods "onnxruntime-c" archive, which SwiftPM fetches from Domovoi's
// own copy (coders-farm-official/domovoi-models, release
// onnxruntime-ios-1.24.2: download.onnxruntime.ai stopped serving it on
// 2026-11-20) and checks against the SHA-256 in that package's manifest at
// this tag, which is upstream's. The xcframework inside has an `ios-arm64` slice, an
// `ios-arm64_x86_64-simulator` slice and a `macos-arm64_x86_64` slice, so the
// same library runs here under `swift test` and in the app (read from the
// archive on 2026-11-14). MIT; the licence card's row and the notices it
// ships are `ios/licences/README.md`'s procedure (`LicencesTests`).
//
// What uses it: room mode's openWakeWord networks and Silero voice detection
// (`OrtWakeNets`, `SileroVad`), through ``OnnxModel``. Later: the phonemizer's
// G2P model and Piper voices — against THIS copy, never a second one (plan
// 2.2: two ONNX Runtimes in one app clash).
//
// ## Away chat's Tor (1.5.0): ios/Vendor/domovoi-tor
//
// `DomovoiTor.xcframework`, the static library native/domovoi-tor's
// build-ios.sh builds from the shared Rust crate (Arti, MIT OR Apache-2.0;
// the same crate as Android's libdomovoi_tor.so). Not in git: that local
// package downloads it from the domovoi-models release (domovoi-tor-arti-*)
// and checks its SHA-256, or takes a local build (DOMOVOI_TOR_XCFRAMEWORK;
// ios/Vendor/README.md). iOS only: `DomovoiTorEngine` calls its three C
// functions (`import DomovoiTorFFI`), and is compiled only where the module
// is there.
//
// ## Calls from away's native library (1.6.0): ios/Vendor/domovoi-calls
//
// `DomovoiCalls.xcframework` (native/domovoi-calls: the direct link and the
// call codec, libsodium, libopus, libuv and libudx, all permissive), the
// module `DomovoiCallsFFI`: the published domovoi-calls-1.0.0 release,
// checksummed, or a local build DOMOVOI_CALLS_XCFRAMEWORK names
// (ios/Vendor/README.md). `DirectCallNative` compiles its binding only where
// the module is there (not while a new version's package is the stand-in).
let package = Package(
    name: "DomovoiKit",
    platforms: [
        .iOS(.v18),
        .macOS(.v15),
    ],
    products: [
        .library(name: "DomovoiKit", targets: ["DomovoiKit"]),
    ],
    dependencies: [
        .package(path: "../../Vendor/onnxruntime-swift-package-manager"),
        .package(path: "../../Vendor/domovoi-tor"),
        .package(path: "../../Vendor/domovoi-calls"),
    ],
    targets: [
        .target(
            name: "DomovoiKit",
            dependencies: [
                .product(name: "onnxruntime", package: "onnxruntime-swift-package-manager"),
                // Away chat's Tor (Arti), iOS only: the xcframework has no
                // Mac slice, so `swift test` here builds without it and
                // `AwayTransports.forApp()` is the placeholder on the Mac.
                .product(name: "DomovoiTor", package: "domovoi-tor", condition: .when(platforms: [.iOS])),
                // Calls from away's native library (DomovoiCallsFFI), iOS
                // only, as the Tor: `DirectCallNative.swift` uses it where
                // the module is there.
                .product(name: "DomovoiCalls", package: "domovoi-calls", condition: .when(platforms: [.iOS])),
            ],
            // What the Rust static library needs from the system, as rustc's
            // native-static-libs says (build-ios.sh prints it): libiconv,
            // beside libSystem, which every app links anyway.
            linkerSettings: [
                .linkedLibrary("iconv", .when(platforms: [.iOS])),
            ]
        ),
        .testTarget(
            name: "DomovoiKitTests",
            dependencies: ["DomovoiKit"],
            // Bytes the tests load by name (`Bundle.module`): the tiny ONNX
            // model ios/scripts/make-onnx-fixture.py writes, and room mode's
            // fixture audio when R1 adds it. Never a pretrained wake-word
            // model: their licence keeps them out of the repo (Android's rule).
            resources: [
                .copy("Fixtures"),
            ]
        ),
    ]
)
