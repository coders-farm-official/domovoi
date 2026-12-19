# domovoi_tor: away chat's Tor

Chat from away (Domovoi 1.5.0) reaches the house's away onion over Tor. This
crate is the Tor part, shared by both apps: [Arti](https://gitlab.torproject.org/tpo/core/arti)
(the Tor Project's Tor in Rust, MIT OR Apache-2.0) as an embedded onion client
with client authorization, used as a byte pipe. Away chat's own protocol
(the `DAC1` preface, Noise IK, framed messages) stays in Kotlin and Swift.

- `start(state, cache, authDir[, trustedPrefix])` bootstraps one Tor client
  (blocking, up to two minutes). `authDir` holds `<onion56>.auth_private`
  (`<onion56>:descriptor:x25519:<base32 private key>`, 0600, folder 0700),
  read through Arti's stable C-Tor client keystore. The app writes it when
  Tor starts and deletes it on stop; `state/` and `cache/` stay.
- `open(onion, port)` returns a file descriptor: one end of a Unix socket
  pair, the other end copied to and from the Tor stream.
- `stop()` drops the client.

C ABI for the iPhone app: `dtor_start`, `dtor_open`, `dtor_stop`. JNI for the
Android app: `com.domovoi.app.away.ArtiTor` (`nativeStart`, `nativeOpen`,
`nativeStop`, `nativeLastError`). Results are a descriptor or `0` (ok), or a
negative code (`src/lib.rs`, and `DTOR_*` in `include/domovoi_tor.h`):

| Code | Name | Meaning |
|---|---|---|
| `0` | `OK` | started (`start`); `open` returns a descriptor, `>= 0` |
| `-1` | `ERR_FAILED` | anything else; `last_error()` says what, in Arti's words |
| `-2` | `ERR_NOT_STARTED` | `open` with no client running |
| `-3` | `ERR_NOT_FOUND` | the onion's descriptor isn't there (down, not published yet) |
| `-4` | `ERR_CLIENT_AUTH` | the onion wants a client-auth key this phone lacks, or a different one |
| `-5` | `ERR_TIMEOUT` | the bootstrap or the connection took longer than two minutes |
| `-6` | `ERR_PANIC` | a panic inside Tor, caught |
| `-7` | `ERR_STOPPED` | not a failure: `stop` (or a newer `start`) came in while this `start` bootstrapped or this `open` connected, so it ended as asked; don't show it as an error |

**ML-KEM-768 and the hybrid combiner (1.6.0).** Away chat's `DAC2`
handshake (design note PQ-HYBRID.md, 2.2 and 6.2) mixes an ML-KEM-768
secret (FIPS 203 final) into the Noise keys. Both apps take it from here,
`src/pq.rs`, built on Cryspen's libcrux-ml-kem (Apache-2.0), pinned exactly
(`=0.0.12`), `mlkem768` only; its `kyber` feature (round-3 Kyber, not FIPS
203) stays off, which a test and CI's `cargo tree` check hold. The ML-KEM
private key never leaves the library: `keygen` returns an opaque handle (a
number, so a stale or repeated one is an error code, never a crash),
`decapsulate` uses it up, `free` drops one not used; the key is wiped when
its handle goes. `validate_ek` and `encapsulate` (explicit randomness, or
fresh) are the answerer's side, for tests and a loopback house: encapsulate
always runs FIPS 203's encapsulation-key check first. `combine` is the note's
HKDF-SHA256 combiner (`k_i2r`, `k_r2i`, `h_pq`; link labels `fh-session`,
`fh-pairing`, `away`). C ABI: `dtor_pq_*` in `include/domovoi_tor_pq.h`
(same module, `DomovoiTorFFI`; new codes `DTOR_ERR_PQ_HANDLE` -8 and
`DTOR_ERR_PQ_INVALID` -9). JNI: `com.domovoi.app.away.HybridKem`
(`nativeKeygen`, `nativeDecapsulate`, `nativeFree`, `nativeValidateEk`,
`nativeEncapsulate`, `nativeCombine`). The tests (`src/pq_tests.rs`) check
NIST ACVP and C2SP CCTV known answers (`testdata/mlkem768_vectors.json`,
which says where each came from) and the shared
`domovoi/tests/vectors/pq_hybrid.json` the other platforms read. CI runs
`cargo test --locked` here (job `native-tor`). The binaries carry it from
the release `domovoi-tor-arti-0.49.0-pq1` on (below); the apps can call it
only when built against that release or a later one.

**Threads.** The apps may call these from any thread, in any order. Every
`start` and `stop` moves a generation counter on, and a `start` installs its
client only if nothing moved it while it bootstrapped; `stop` and a newer
`start` also cancel a bootstrap in progress at once. One `start`
bootstraps at a time (the folders are one client's), and `stop` cancels
connects in progress and waits briefly for them, so the runtime and every
stream have ended when it returns. The crate's tests drive these races
without a network (`src/tests.rs`).

**SIGPIPE.** The library lives in an app, where Rust's own start-up (which
ignores SIGPIPE) never ran, so a write to a socket whose other end closed
would end the app: ours when the app closes its end mid-stream, or the
app's when the stream ends while it writes. On Apple both ends of the
socket pair have `SO_NOSIGPIPE`, so no write to either raises it. On
Android (Linux has no `SO_NOSIGPIPE`) the crate writes its end with
`send(MSG_NOSIGNAL)`, and, since Android leaves SIGPIPE at its default
action in app processes (an Android 14 emulator's `/proc/<app>/status`:
`SigIgn` 0x1, SIGHUP only) while the app writes its end with
`FileOutputStream`, `start` sets SIGPIPE to ignored, unless the app set
something else: the app's write then fails with EPIPE, an IOException. The
tests do both with SIGPIPE at its default action, in a child process, and
check it lives (and that an unprotected write in the same harness does
die).

```bash
cargo test --locked     # in native/domovoi-tor, on the Mac (or Linux)
```

## Pins

- `arti-client = "=0.49.0"` (Arti 2.9.0) and its `tor-*` crates exactly;
  `Cargo.lock` is committed and every build is `--locked`. Stable features
  only: tokio, rustls (ring), onion-service-client, vanguards, keymgr,
  static-sqlite, compression.
- Rust 1.100.1, cargo-ndk 4.1.2, NDK r29 (29.0.14206865), Android API 26;
  for the iPhone, Xcode and iOS 18.0.
- Arti moves only for a reason (a security fix or a needed feature), never
  just because a new one is out ("Releases" below).
- Release profile: `opt-level = "z"`, LTO, one codegen unit, stripped;
  `panic = "unwind"` so each FFI entry's `catch_unwind` turns a panic into
  `ERR_PANIC` instead of ending the app.

## Releases: the binaries live on domovoi-models, not in git

The built libraries are not committed. Each Arti version's binaries are a
release of [coders-farm-official/domovoi-models](https://github.com/coders-farm-official/domovoi-models),
tagged `domovoi-tor-arti-<arti-client version>` (today
`domovoi-tor-arti-0.49.0-pq1`), as the ONNX Runtime mirror there is. From
app 1.6.1 the Android files come from the canonical Linux build of that
release, published as the same name plus `-linux<N>` (today
`domovoi-tor-arti-0.49.0-pq1-linux1`; `native/canonical/README.md`); the
iPhone's xcframework stays in the release without it. A rebuild
with the same Arti (a change to this crate, such as the ML-KEM layer, or
another dependency's fix) never replaces a published release, whose assets
the apps already pin: it gets a `-pqN` style suffix, counting up
(`domovoi-tor-arti-0.49.0-pq1`, then `-pq2`), and the next Arti bump starts
without one again.

| Asset | What |
|---|---|
| `libdomovoi_tor-<abi>.so` (`arm64-v8a`, `armeabi-v7a`, `x86_64`, `x86`) | the Android libraries, one file each, so a build fetches only the ABIs it packages and each file's hash is the one build-android.sh prints |
| `DomovoiTor.xcframework.zip` | the iPhone's xcframework, zipped reproducibly, as SwiftPM downloads it |
| `SHA256SUMS` | every asset's SHA-256 |
| `BUILD-INFO.txt` | what built them (both platforms' BUILD-INFO) |

The repository keeps only the hashes and what built them:
`android/native/domovoi-tor/SHA256SUMS` and `BUILD-INFO.txt`, and
`ios/Vendor/domovoi-tor/SHA256SUMS`, `BUILD-INFO.txt` and the `checksum` in
its `Package.swift`. The app builds download the pinned assets and **fail
on any mismatch**, so a release built without its tests still checks what
it ships.

**Bump Arti only for a reason**: a security fix, or a feature away chat
needs. Not every monthly Arti release: each bump is a new release of
binaries, and a new round of reproducing them. Ask the owner before
publishing any release after `domovoi-tor-arti-0.48.0`. A bump is: move the
pins in `Cargo.toml`, `cargo update`, rebuild both platforms with
`--install` (which records the new hashes and BUILD-INFO, and the new
`checksum` in Package.swift), write the licence notices again, check a
second clean build gives the same bytes, then `bash
native/domovoi-tor/release-assets.sh <dir>` gathers the assets and prints
the `gh release create` line; change the release name in
`android/app/build.gradle.kts` (`domovoiTorRelease`) and
`ios/Vendor/domovoi-tor/Package.swift` (`release`) to match. A same-Arti
rebuild is the same steps without moving the pins, and its suffix goes to
release-assets.sh as `DTOR_RELEASE_SUFFIX` (`DTOR_RELEASE_SUFFIX=-pq1 bash
native/domovoi-tor/release-assets.sh <dir>` stages
`domovoi-tor-arti-<version>-pq1`).

## Android

```bash
bash native/domovoi-tor/build-android.sh            # build all four ABIs, compare with android/native/domovoi-tor/SHA256SUMS
bash native/domovoi-tor/build-android.sh --install  # ...and record them as the new SHA256SUMS and BUILD-INFO.txt
```

It checks the pinned rustc, cargo-ndk and NDK, builds with
`cargo ndk --locked --platform 26 -t <abi>` for arm64-v8a, armeabi-v7a,
x86_64 and x86 (the ABIs the app ships), with `--remap-path-prefix` for the
crate and Cargo's folders, `SOURCE_DATE_EPOCH`, and 16 KB pages for the
64-bit libraries, into `native/domovoi-tor/target/android/jniLibs/<abi>/`.
About 40 s per ABI on the owner's Mac.

**The app's build** (`android/app/build.gradle.kts`, task `domovoiTorLibs`)
puts `libdomovoi_tor.so` for each ABI it packages into
`app/build/domovoi-tor/jniLibs/`, before the native libraries are merged:

- By default it downloads
  `https://github.com/coders-farm-official/domovoi-models/releases/download/domovoi-tor-arti-0.49.0-pq1-linux1/libdomovoi_tor-<abi>.so`
  (plain HTTPS, no account; CI does the same), checks it against
  `android/native/domovoi-tor/SHA256SUMS`, and keeps it in the Gradle
  home's `caches/domovoi-tor/<sha256>/`, so it is fetched once per machine.
- `-Pdomovoi.tor.url=<base>` fetches `<base>/libdomovoi_tor-<abi>.so`
  instead: a mirror, or a local copy of the release's files
  (`http://127.0.0.1:<port>`, `file:///...`). Still hash-checked.
- `-Pdomovoi.tor.fromSource[=<dir>]` takes `<dir>/jniLibs/<abi>/libdomovoi_tor.so`
  (relative to `android/`; with no value, `../native/domovoi-tor/target/android`,
  where build-android.sh writes them) and never downloads. Still
  hash-checked: a build that doesn't reproduce the published bytes stops.

Any mismatch, a missing ABI, or a download that fails three times stops the
build. `NativeTorLibraryTest` then checks what the task verified (when it
ran in the same build: `./gradlew testDebugUnitTest assembleDebug`): each
library for its ABI, the four JNI calls, 16 KB pages, no build paths.

**F-Droid** builds the app from source and never downloads: its build
recipe runs `bash native/domovoi-tor/build-android.sh` (with the pinned Rust
toolchain, cargo-ndk and the NDK installed by its `sudo`/`srclibs` steps)
before Gradle, as it runs `android/native/sherpa-onnx/build-native.sh`, and
builds with `gradleprops: [domovoi.tor.fromSource]`. Its libraries must
match the published hashes, as its APK must match the owner's.

After any `Cargo.lock` change, write the licence notice again:
`python3 native/domovoi-tor/third_party_licences.py`
(android/licences/domovoi-tor/THIRD-PARTY-LICENSES.txt, and its line in
android/licences/SHA256SUMS). One crate is MPL-2.0 (option-ext, unmodified)
and one is under the Unlicense alone (async_executors 0.7.0); both apps'
licence cards credit them by name. The rest are permissive.

## iPhone

```bash
bash native/domovoi-tor/build-ios.sh            # build, compare with ios/Vendor/domovoi-tor/SHA256SUMS
bash native/domovoi-tor/build-ios.sh --install  # ...and record it (SHA256SUMS, BUILD-INFO.txt, Package.swift's checksum)
```

It builds the same crate as a static library (`cargo rustc --locked
--crate-type staticlib`) for `aarch64-apple-ios` (the iPhone) and for
`aarch64-apple-ios-sim` and `x86_64-apple-ios` (one universal Simulator
library: the app's Simulator builds are both architectures), with
`IPHONEOS_DEPLOYMENT_TARGET` set to the app's (18.0, checked against
`ios/project.yml`), the same `--remap-path-prefix` and `SOURCE_DATE_EPOCH`
as Android's (and `-ffile-prefix-map` for the C parts), then
`strip -S -x` (a static library isn't linked, so the profile's `strip`
doesn't reach it). It packages the two libraries with `include/`
(`domovoi_tor.h` and the module map for `DomovoiTorFFI`) as
`DomovoiTor.xcframework` and zips it with fixed dates, modes and order
(`DomovoiTor.xcframework.zip`), into `native/domovoi-tor/target/ios/`.
Needs Xcode and the three Rust targets (`rustup target add
aarch64-apple-ios aarch64-apple-ios-sim x86_64-apple-ios`); about a minute
per target on the owner's Mac.

**The app's build**: `ios/Vendor/domovoi-tor/Package.swift`, the local
package DomovoiKit links on iOS only (`DomovoiTorEngine`), is
`.binaryTarget(url:checksum:)`: SwiftPM (Xcode, xcodebuild, `swift build`,
CI) downloads `DomovoiTor.xcframework.zip` from the release and refuses it
unless its SHA-256 is the `checksum` there (the zip's line in SHA256SUMS).
To build against a local build instead, before a release exists or
offline, set `DOMOVOI_TOR_XCFRAMEWORK` to the zip (or the xcframework),
relative to `ios/Vendor/domovoi-tor`:

```bash
export DOMOVOI_TOR_XCFRAMEWORK=../../../native/domovoi-tor/target/ios/DomovoiTor.xcframework.zip
```

SwiftPM doesn't check a local file's checksum; `DomovoiTorLibraryTests`
holds its files to SHA256SUMS. Xcode started from the Dock doesn't see the
shell's variables: build from a shell (`ios/scripts/build-sim.sh`,
`xcodebuild`), or use the release.

sysinfo 0.38.4 (through tor-memquota) doesn't build for iOS, so both
platforms build it from `vendor/sysinfo-0.38.4` (`[patch.crates-io]`), a
one-line fix upstream made in 0.40.0; `vendor/README.md` has the change and
when to drop it. The iPhone app's licence notice is
`python3 native/domovoi-tor/third_party_licences.py --ios`
(ios/licences/notices/domovoi-tor/THIRD-PARTY-LICENSES.txt: the crates of
all three targets); write it again after any `Cargo.lock` change, as
Android's.
