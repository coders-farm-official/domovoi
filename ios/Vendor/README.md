# Vendored packages

## onnxruntime-swift-package-manager (1.24.2)

Microsoft's Swift package for ONNX Runtime, at tag `1.24.2` (commit
`b7fb7f7dea8a2469e6335d95a61b8f36d0dc83b2`), MIT (`LICENSE` in the folder).
The GitHub repository it came from, `microsoft/onnxruntime-swift-package-manager`,
stopped answering on 2026-11-17, which broke every fresh package resolve of
`ios/Packages/DomovoiKit`. The files here are that tag's, unchanged, except
that the `.github`, `.pipelines` and `.config` folders (its own CI) are left
out.

The library itself is not in this folder: `Package.swift` downloads the
CocoaPods `onnxruntime-c` archive (and `onnxruntime-extensions-c`) and checks it
against the SHA-256 written in that file. `download.onnxruntime.ai` stopped
serving both on 2026-11-20 (a wrong certificate, then 404), so they come from
Domovoi's own byte-for-byte copies on the `onnxruntime-ios-1.24.2` release of
github.com/coders-farm-official/domovoi-models; the checksums are upstream's
(`f7100a992d2a8135168c8afd831e6a58b465349101982aa58b3e11d36e600b54` for
`pod-archive-onnxruntime-c-1.24.2.zip`). To move to a newer ONNX Runtime,
replace this folder with that version's files (and their checksum) from a
source you trust, and keep this note current.

## domovoi-tor (away chat's Tor: Arti)

Not a third-party package: `DomovoiTor.xcframework` is built from the
repository's own `native/domovoi-tor` crate (Arti 2.9.0, the Tor Project's
Tor in Rust, MIT OR Apache-2.0, and the crates its `Cargo.lock` pins) by
`native/domovoi-tor/build-ios.sh`: a static library for the iPhone
(`ios-arm64`) and a universal one for the Simulator
(`ios-arm64_x86_64-simulator`), each with `domovoi_tor.h` as the module
`DomovoiTorFFI`. It is not in git. Zipped reproducibly, it is the
`DomovoiTor.xcframework.zip` asset of the `domovoi-tor-arti-0.49.0-pq1` release
of github.com/coders-farm-official/domovoi-models; `Package.swift` here is
`.binaryTarget(url:checksum:)` for it, so SwiftPM downloads it and refuses
any other bytes. `SHA256SUMS` holds the zip's hash (the package's
`checksum`) and every file's in it (`DomovoiTorLibraryTests` checks them),
`BUILD-INFO.txt` says what built it. DomovoiKit depends on this package,
iOS only.

Before a release exists, or offline, build against a local build instead:

```bash
bash native/domovoi-tor/build-ios.sh
export DOMOVOI_TOR_XCFRAMEWORK=../../../native/domovoi-tor/target/ios/DomovoiTor.xcframework.zip
ios/scripts/build-sim.sh
```

(the path is relative to this folder; SwiftPM doesn't check a local file's
checksum). **Debug builds only**: the app's "Check the Tor library" build
phase (`ios/scripts/check-tor-binary.sh`) fails a Release build while the
variable is set, and fails it unless the `libdomovoi_tor.a` Xcode linked
hashes to its slice's line in `SHA256SUMS` (that also catches a local build
Xcode kept after the variable went; File > Packages > Reset Package Caches
clears it). A Debug build only warns. `ios/scripts/release.sh` refuses the
variable before it archives. Its licence notice is
`ios/licences/notices/domovoi-tor/THIRD-PARTY-LICENSES.txt`.

## domovoi-calls (calls from away's native library)

Not a third-party package: `DomovoiCalls.xcframework` is built from the
repository's own `native/domovoi-calls` (the direct link and the call codec:
libsodium 1.0.21, libopus 1.5.2, libuv 1.51.0 and libudx, each at an exact
commit, all permissive) by `native/domovoi-calls/build-ios.sh`: a static
library for the iPhone (`ios-arm64`) and a universal one for the Simulator
(`ios-arm64_x86_64-simulator`), each with `domovoi_calls.h` as the module
`DomovoiCallsFFI`. It is not in git. It is the
`DomovoiCalls.xcframework.zip` asset of the `domovoi-calls-1.0.2-apple1` release (the iPhone's build of the 1.0.2 sources, with libuv's sendmsg_x/recvmsg_x patched out; staged until it is published) of
github.com/coders-farm-official/domovoi-models, which is published:
`Package.swift`'s `published` is true, so it is
`.binaryTarget(url:checksum:)`, SwiftPM refuses any other bytes, and
`canImport(DomovoiCallsFFI)` is true. (While a new version isn't published
yet, `published` is false and the package is an empty stand-in module,
`Unpublished/`, with `canImport(DomovoiCallsFFI)` false.)
`SHA256SUMS` holds the zip's hash (the package's `checksum`) and every
file's in it, `BUILD-INFO.txt` says what built it.

Offline, or to test a new build, build against a local one:

```bash
bash native/domovoi-calls/build-ios.sh
export DOMOVOI_CALLS_XCFRAMEWORK=../../../native/domovoi-calls/target/ios/DomovoiCalls.xcframework.zip
ios/scripts/build-sim.sh
```

(relative to `ios/Vendor/domovoi-calls`; SwiftPM doesn't check a local
file's checksum, build-ios.sh holds it to SHA256SUMS). **Debug builds
only**: the app's "Check the calls library" build phase
(`ios/scripts/check-calls-binary.sh`) fails a Release build while the
variable is set, and fails it unless a linked `libdomovoi_calls.a` hashes to
its slice's line in `SHA256SUMS`; `ios/scripts/release.sh` refuses the
variable before it archives. The header and module map are in
`Headers/DomovoiCallsFFI/`, so they never collide with DomovoiTor's in the
app's `include/` folder. DomovoiKit depends on it (iOS only) and binds it in
`DirectCallNative.swift` where `canImport(DomovoiCallsFFI)`. Its licence
notice is `native/domovoi-calls/THIRD-PARTY-LICENSES.txt`, copied to
`ios/licences/notices/domovoi-calls/` with its `LicenceRule`; copy it again
whenever a pin moves.
