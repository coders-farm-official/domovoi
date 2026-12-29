# domovoi-calls: calls from away, the phone's native library

Calls from away (1.6.0, phase C3) carry their audio on a direct link between
the phone and the house's fast-transfer helper (`domovoi/fh_direct`), never
over Tor. This is the phone's side of that link, one C library for both apps:
Android through its JNI shim (`com.domovoi.app.calls.direct.NativeCalls`),
the iPhone through the module `DomovoiCallsFFI` (`include/domovoi_calls.h`).
The contract is docs/API_REFERENCE.md §3.13d, "Calls from away".

It is the helper's code for a phone, wire for wire:

| Here | The house's | What |
|---|---|---|
| `src/dc_link.c` (the step) | `link.js` `Attempt.run`, `_onProbe`, `_confirm`; `probe.js` | TRANSPORT.md's 42-byte probes, HMAC over the two token halves; the phone is always the attempt's initiator (active in `dial` and `punch`), probes every 50 ms for 10 s, picks the best pair that answered by `KIND_PRIORITY` after 250 ms, sends SELECT three times |
| `src/dc_link.c` (the stream) | `link.js` `connect`, `streamIds` | a UDX stream (libudx) on the pair, ids from the attempt id |
| `src/dc_crypto.c` | `@hyperswarm/secret-stream` 6.9.2's Noise (noise-handshake 4.2.1, noise-curve-ed 2.1.0) | `Noise_XX_Ed25519_ChaChaPoly_BLAKE2b`, the house's key checked |
| `src/dc_link.c` `secure()` | `pq.js` `streamKeys`; secret-stream `_setupSecretStream`, `_setupSecretSend` | the psk mixed into the keys and the hash, secretstream on the ordered stream, the first frame's HMAC both ways, ordered keepalives every 15 s, the unordered messages' secretbox keys from the hash |
| `src/dc_opus.c` | `opus.js` | libopus 1.5.2: 16 kHz mono, VOIP, 20 ms, 24 kbit/s, in-band FEC (10 %), DTX |
| `src/dc_call.c` (optional) | `call.js` `CallSession` | the call session in C; the apps run their own (Kotlin, Swift) |

## The API

`include/domovoi_calls.h` is the whole of it, with every rule in its
comments. In short: `dc_keypair` / `dc_random` (the call's key pair, token
half and pq half), `dc_link_new` (binds the call's UDP socket, starts the
link's thread), `dc_link_port` and `dc_link_local_addresses` (this phone's
candidates), `dc_link_stun`, `dc_link_connect` (runs the step after
`go_delay_ms`), `dc_link_wait` / `dc_link_info_get` (state, reason, pair,
`pq`), `dc_reason_text` and `dc_link_result_step` (call.result's words),
`dc_link_send` / `dc_link_recv` (the unordered messages: call.js frames),
`dc_link_close` / `dc_link_free`, and the codec `dc_opus_*` (encode, decode,
decode from the next packet's FEC, concealment). Every function may be
called from any thread; a link's network work runs on its own thread.

### Using it from the apps

Both apps run call.js's session themselves (the seq window, the jitter
buffer, keepalives, reports, BYE, link lost) and use only the link, the keys
and the codec:

- **prepare** (before `call.media`): `dc_keypair` (its `pub` is call.media's
  "pub"), `dc_random` 32 bytes twice (token_half, pq_half), `dc_link_new`
  (port 0; IPv6 on), then the candidates: `dc_link_local_addresses` (kinds
  "lan" for IPv4 and "ipv6" for IPv6, filtered by the app's
  usable-candidate rule before they leave), plus, optionally, one
  `dc_link_stun` (a "stun" candidate). The house's STUN list only arrives in
  call.media's answer, after the candidates went: use servers already known
  (an earlier answer's list from the same house, and only if that answer said
  `"outside_lookups": true`), or none. A punch works without it: the phone
  probes first, and the house answers each probe at the address it came from
  (the phone's NAT mapping).
- **open** (after call.media's answer): `dc_link_connect` with the call
  id's first 16 bytes, the key pair, both token halves, the house's "pub",
  the psk (`dc_call_psk`, or the app's own, the same), the house's filtered
  candidates, the step (`dial` or `punch`) and `go_delay_ms`. Then
  `dc_link_wait` until the state leaves PROBING and HANDSHAKE: CONNECTED (send
  call.result `connected: true` with `dc_link_result_step`; "Future-proof"
  needs `pq` here and the house's `connected` event saying so) or FAILED
  (call.result `connected: false` with `dc_reason_text(reason)`).
- **events**: a reader thread on `dc_link_recv(link, buf, cap, -1)`: each
  length is one message for the session; DC_ERR_CLOSED is "closed".
- **send**: `dc_link_send`, which only queues (never blocks).
- **close**: `dc_link_close` (any thread, more than once), then
  `dc_link_free` once the reader has stopped.
- **the codec**: one `dc_opus_new` per call; `dc_opus_encode` always gives
  1..400 bytes (DTX makes 1- or 2-byte packets for silence, and call.js
  sends those as they are); `dc_opus_decode`, `dc_opus_decode_fec(next)`,
  `dc_opus_conceal`.

On Android each is a `NativeCalls.native*` call with byte arrays (PCM as
640-byte little-endian frames) and Long handles;
`NativeCalls.available` is false when the library isn't in the build. On the
iPhone, `import DomovoiCallsFFI` under `#if canImport(DomovoiCallsFFI)`.

## The sources: pinned, all permissive

The four libraries are git submodules under `third_party/`, at exactly the
commits `sources.sh` names (`domovoi/tests/test_calls_native_pins.py` holds
the gitlinks, `.gitmodules` and `sources.sh` together, and checks the
versions are the house's):

| Library | Licence | Pin | Why this one |
|---|---|---|---|
| libsodium 1.0.21 | ISC | `79a59b7a0ace344ccf02e82e8609c88974e76a3b` | the commit sodium-native 5.2.2 (the helper's) builds |
| libopus 1.5.2 | BSD-3-Clause | tag v1.5.2, `ddbe48383984d56acd9e1ab6a090c54ca6b735a6` | the house's codec (`scripts/dev/fh_direct_opus.sh`); the tag's `celt/`, `silk/`, `src/` and `include/` are byte for byte the release tarball that script pins |
| libuv 1.51.0 | MIT | tag v1.51.0, `5152db2cbfeb5582e9c27c5ea1dba2cd9e10759b` | the release that libudx commit asks for |
| libudx | Apache-2.0 | `040a316f300aa47ed5223de53eea91d90d00748b` | the commit udx-native 1.22.2 (the helper's) builds |

`git submodule update --init native/domovoi-calls` fetches them. A build
checks each is at its pin with no local change; a checkout without them gets
each cloned at its pin into `target/sources/` (unless `DC_NO_FETCH=1`).
There is no CMake: `sources.sh` lists each library's sources (from its own
CMakeLists or .mk files at the pin) and their flags, and every build
compiles them in a fixed order with fixed flags and `-ffile-prefix-map`.
libopus is built as the house builds it: float, no intrinsics, no DNN.

`bash native/domovoi-calls/third_party_licences.sh` writes
`THIRD-PARTY-LICENSES.txt` (each library's own licence files at its pin);
run it again whenever a pin moves. The apps' licence screens take it when
they start shipping the library: Android's
`android/licences/domovoi-calls/THIRD-PARTY-LICENSES.txt` (and its line in
`android/licences/SHA256SUMS`), the iPhone's
`ios/licences/notices/domovoi-calls/` (and its `LicenceRule`).

## Tests

```bash
bash native/domovoi-calls/tests/interop.sh --modules-tar domovoi-fh-direct-modules.tar
```

The interop test (`tests/interop.js`): the house's own helper code (link.js's
Endpoint and Attempt with the psk, call.js's CallSession, opus.js with the
house's opus.wasm) against this library (`tests/dc_peer.c`, built for this
computer by `build-host.sh`) on loopback. It checks the handshake, the psk
and secretstream (both sides mixed, `pq`), Opus both ways (each side's
marker tone heard by the other), FEC recovery of lost packets both ways
(every single loss replayed with both codecs: recovered against the real
frame vs. concealment), keepalives, reports, BYE both ways, link lost after
10 s of silence, a wrong psk, a psk on one side only, a wrong house key, a
dial's kind rule, and STUN through the link's socket. The house's
`node_modules` come from the vendored tar (CI's fh-direct artifact or a
release's, checked against `domovoi/fh_direct/vendor.json`), or `npm ci` in
the scratch copy with `FH_OPUS_WASM` or `scripts/dev/fh_direct_opus.sh`.

The same test runs the apps' builds:

- `tests/simulator.sh UDID`: dc_peer linked against the xcframework's
  Simulator slice, inside the iOS Simulator (`simctl spawn`).
- `tests/emulator.sh`: dc_peer linked against build-android.sh's library on
  an Android emulator, reaching the house at 10.0.2.2 through the
  emulator's NAT (a real NAT punch); `--jni APK CLASSES` drives the app's own
  `NativeCalls` binding from the debug APK instead (`tests/android/JniPeer.java`).

`bash native/domovoi-calls/tests/unit.sh` runs `tests/unit_test.c`, which needs
no house: the STUN lookup's lifetime when the link closes during the name
lookup, the deadline covering that lookup, the rule that a STUN server must
resolve to a public, globally routable address (checked in C after the
lookup, `dc_stun_address_public`, so for both apps), and `nativeLinkSend`'s
range check. Its name lookups are scripted by building the library with
`-Dgetaddrinfo=dc_test_getaddrinfo` (the test's own); never in a phone build.

`build-host.sh` takes `DC_HOST_CFLAGS` (the test ran clean under
`-fsanitize=address,undefined` and `-fsanitize=thread`). No CI workflow runs
these yet.

## Releases: the binaries live on domovoi-models, not in git

As native/domovoi-tor's. Each version's binaries are a release of
[coders-farm-official/domovoi-models](https://github.com/coders-farm-official/domovoi-models),
tagged `domovoi-calls-<version>` (`DC_VERSION` in `sources.sh`, today 1.0.2, the published one the apps pin):
`libdomovoi_calls-<abi>.so` (arm64-v8a, armeabi-v7a, x86_64, x86),
`DomovoiCalls.xcframework.zip`, `SHA256SUMS`, `BUILD-INFO.txt` and
`THIRD-PARTY-LICENSES.txt`. The repository keeps only the hashes and what
built them: `android/native/domovoi-calls/SHA256SUMS` and `BUILD-INFO.txt`,
`ios/Vendor/domovoi-calls/SHA256SUMS`, `BUILD-INFO.txt` and the `checksum`
in its `Package.swift`.

**Published.** The owner published `domovoi-calls-1.0.2`, so normal builds
fetch it and check every byte:

- Android: `domovoiCallsRelease` in `android/app/build.gradle.kts` is
  `"domovoi-calls-1.0.2-linux1"`, the canonical Linux build of the same
  sources (`native/canonical/README.md`: two unlike builders made the same
  bytes; from app 1.6.1 the Android hashes come only from there), so every
  build packages the library for each ABI
  it ships (`NativeCalls.available` is true). `-Pdomovoi.calls.fromSource`
  (this computer's build-android.sh output, held to SHA256SUMS) or
  `-Pdomovoi.calls.url` take it from elsewhere, still hash-checked.
- iPhone: `published` in `ios/Vendor/domovoi-calls/Package.swift` is true,
  so SwiftPM downloads the release's `DomovoiCalls.xcframework.zip` and
  refuses it unless it matches `checksum` (`canImport(DomovoiCallsFFI)` is
  true). `DOMOVOI_CALLS_XCFRAMEWORK` names a local build instead (Debug
  only):
  `export DOMOVOI_CALLS_XCFRAMEWORK=../../../native/domovoi-calls/target/ios/DomovoiCalls.xcframework.zip`
  (relative to `ios/Vendor/domovoi-calls`).

A new version isn't published at first: `domovoiCallsRelease` is null and
`published` false (an Android build then packages no library, and the
iPhone's package is an empty stand-in module) until its release is.

A release is: build both platforms with `--install` (records the hashes,
BUILD-INFO and Package.swift's checksum), check a second clean build gives
the same bytes (each script without `--install` says so), run the interop
test, `bash native/domovoi-calls/release-assets.sh <dir>` (gathers and
checks the assets, prints the `gh release create` line; it publishes
nothing), the owner publishes, then one change sets `domovoiCallsRelease`
and `published = true`. A new pin or a code change is a new `DC_VERSION`.

## Android

```bash
bash native/domovoi-calls/build-android.sh            # build all four ABIs, compare with android/native/domovoi-calls/SHA256SUMS
bash native/domovoi-calls/build-android.sh --install  # ...and record them as the new SHA256SUMS and BUILD-INFO.txt
```

NDK r29 (29.0.14206865, as domovoi-tor's), API 26, `-O2`, the library
linked with 16 KB pages, `--gc-sections`, a version script exporting only
the JNI calls and `dc_*`, a content-derived build id, stripped; about 20 s
for all four ABIs. Sizes (1.0.0): arm64-v8a 595,888 bytes, armeabi-v7a
515,180, x86_64 737,536, x86 631,176. It needs only libc, libm and libdl.

The app's Gradle task `domovoiCallsLibs` (as `domovoiTorLibs`) packages
`libdomovoi_calls.so` for each ABI it ships: downloaded from the release
(cached in the Gradle home's `caches/domovoi-calls/`), or
`-Pdomovoi.calls.fromSource[=<dir>]`, or `-Pdomovoi.calls.url=<base>`, and
stops the build on any hash mismatch. `NativeCallsLibraryTest` checks what it
packaged: the recorded bytes, each for its ABI, every `external fun` of
`NativeCalls` exported, 16 KB pages, no build paths. **F-Droid** builds from
source and never downloads: its recipe runs
`bash native/domovoi-calls/build-android.sh` (with the submodules and NDK
r29) before Gradle and builds with `gradleprops: [domovoi.calls.fromSource]`;
its libraries must match the recorded hashes.

## iPhone

```bash
bash native/domovoi-calls/build-ios.sh            # build, compare with ios/Vendor/domovoi-calls/SHA256SUMS
bash native/domovoi-calls/build-ios.sh --install  # ...and record it (SHA256SUMS, BUILD-INFO.txt, Package.swift's checksum)
```

Xcode's clang, iOS 18.0 (checked against `ios/project.yml`), for
`arm64-apple-ios` and the arm64 and x86_64 Simulator (one universal
library). Each slice is linked (`ld -r`) into one object exporting only the
header's `dc_*` functions, so libsodium's, libuv's, libudx's and libopus's
symbols can't clash with anything else in the app, then a static library,
stripped. `DomovoiCalls.xcframework` carries it with `domovoi_calls.h` and
`module.modulemap` (module `DomovoiCallsFFI`) in `Headers/DomovoiCallsFFI/`,
not at the root of `Headers/`: Xcode copies every static xcframework's
headers into one `include/` folder, and two root module maps (this and
DomovoiTor's) fail the app's build ("Multiple commands produce
.../include/module.modulemap"). Zipped with fixed dates, modes and order. Sizes (1.0.0): the device library 1,083,368 bytes, the
Simulator's 2,405,624, the zip 1,707,990. Run it through the Mac lock when
other sessions share the Mac.

The app's "Check the calls library" build phase
(`ios/scripts/check-calls-binary.sh`, as `check-tor-binary.sh`) fails a
Release build while `DOMOVOI_CALLS_XCFRAMEWORK` is set, or whose linked
`libdomovoi_calls.a` isn't its slice's line in SHA256SUMS (a Debug build
only warns), and `ios/scripts/release.sh` refuses the variable before it
archives.

App Store review: libuv's Darwin UDP code batches datagrams with
`sendmsg_x` and `recvmsg_x`, system calls Apple's SDK doesn't declare (libuv
declares them itself), which review scanners can flag as private API.
`patches/libuv-darwin-no-sendmsg_x.patch` takes `__APPLE__` out of libuv's
sendmmsg/recvmmsg conditions in `src/unix/udp.c`, so Apple sends one
datagram per `sendmsg` (libuv's own path wherever there is no sendmmsg) and
never batch-receives (libudx doesn't ask for `UV_UDP_RECVMMSG`; it always
read with `recvmsg`). The Apple builds (`dc_compile` in `sources.sh`, for
iOS and the macOS test host) apply it to a copy of `udp.c` in the build
folder, never to the submodule, and stop unless the file before and after is
exactly the git blob `sources.sh` pins; `dc_patch_udp` also refuses a patched
`udp.c` that still names either call. Android and the Linux host compile
libuv untouched, so no Android byte changes. BUILD-INFO.txt records the patch
(both blob ids and the patch file's). To check a binary: `nm -u` on each
slice must list none of `_sendmsg_x`, `_recvmsg_x`, `_sendmmsg` or
`_recvmmsg`, and `build-ios.sh` stops if one does. The slice still imports
`_fork`, `_execvp` and the `_posix_spawn*` calls from libuv's `uv_spawn`
(`src/unix/process.c`), never called here (the app's linker drops them), and
`_dlopen` and `_dlsym`, public dlfcn API, from libuv's `uv_dlopen`
(`src/unix/dl.c`). Taking `uv_spawn` out would mean patching libuv's process
code as well; it isn't in the way of review.

The patch changes the build, not the library's sources: `src/` and `include/`
are the same bytes, so the library's own version string (`DC_VERSION`) is
still 1.0.2, and the iPhone's release is named for the platform build, as
Android's canonical one is `domovoi-calls-1.0.2-linux1`:
`domovoi-calls-1.0.2-apple1`, assembled with
`DC_RELEASE_SUFFIX=-apple1 DC_RELEASE_PLATFORMS=ios bash native/domovoi-calls/release-assets.sh <dir>`
(only the xcframework; Android's libraries are the `-linux1` release's, built
by CI). Its source tag is `domovoi-calls-1.0.2-apple1-src`. The iPhone's
`Package.swift` may pin `domovoi-calls-<DC_VERSION>` or its `-apple<N>`.
