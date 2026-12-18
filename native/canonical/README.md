# The phone's native libraries, built the canonical way

The Android app ships two native libraries of ours:

- `libdomovoi_tor.so`: away chat's Tor (Arti), from `native/domovoi-tor`;
- `libdomovoi_calls.so`: calls, from `native/domovoi-calls` and its C submodules (libsodium, opus, libuv, libudx).

Each comes for four ABIs (arm64-v8a, armeabi-v7a, x86_64, x86). The app doesn't build them. Gradle fetches the published files from a `coders-farm-official/domovoi-models` release, or with `-Pdomovoi.{tor,calls}.fromSource` takes a local build. Either way it holds every file to `android/native/domovoi-{tor,calls}/SHA256SUMS` and stops on any difference. That check has no switch to turn it off.

## Why Linux, and why two builders

Up to app 1.6.0 these files were built on the maintainer's Mac. Nobody else could make the same bytes, so the pinned hash was a promise rather than something anyone could check. F-Droid builds on Linux, and it must make exactly the bytes of our signed APK.

A Linux build with the pins below is deterministic and independent of the checkout's path. The 2026-12-18 diagnostic showed this: two builds in different folders gave identical bytes for all eight files. So from app 1.6.1 the canonical files are the Linux ones.

A hash is recorded only when **two unlike builders** made exactly those bytes from the same commit:

| builder | where | network while building |
|---|---|---|
| runner | the bare GitHub Ubuntu runner | cargo offline (`CARGO_NET_OFFLINE`, `--locked`) |
| container | `Dockerfile` here: Debian, pinned by digest, packages from one dated snapshot | none at all (`docker run --network none`) |

The two share no userland. The container's offline build shows that nothing in the build needs or uses the network.

## The pins (`pins.sh`)

- **The NDK:** the r29 Linux zip, by SHA-256. It is the same file sherpa-onnx's rebuild pins.
- **Rust:** 1.100.1, installed by rustup, which checks each component against the release manifest. The manifest itself is pinned by SHA-256 (`RUST_MANIFEST_SHA256`; rustup keeps it as `lib/rustlib/multirust-channel-manifest.toml`), so every component is pinned through it. The build also checks the compiler's commit hash (`rustc -vV`). `compare.py` fails any build made while the manifest pin says `unpinned`.
- **cargo-ndk:** 4.1.2, from crates.io, built with `--locked`.
- **The Tor crate's dependencies:** `cargo fetch --locked`, each checked against `native/domovoi-tor/Cargo.lock`. Only `sysinfo` is vendored, in `native/domovoi-tor/vendor/`.
- **The calls library's C sources:** the submodule pins, checked by `native/domovoi-calls/sources.sh`.

`domovoi/tests/test_native_canonical.py` holds these pins equal to the ones the per-library scripts check.

## Building

```bash
bash native/canonical/build.sh fetch   # network: the NDK zip, Rust, cargo-ndk, sources, crates
bash native/canonical/build.sh build   # no network needed
python3 native/canonical/compare.py native/canonical/work/out
```

The build calls the per-library scripts (`native/domovoi-{tor,calls}/build-android.sh`) with an output folder of its own and `DOMOVOI_NO_COMPARE=1`. That skips only their comparison with the recorded hashes, which `compare.py` does; any other failure stops the build. Each script writes its `BUILD-INFO.txt` beside its files, in the form `scripts/release/sbom.py` reads, with the source line naming the trees compiled in. The build adds the canonical lines to it: the builder, the CI run, the commit, `rustc -vV`, the Rust manifest's SHA-256, cargo-ndk and the NDK zip's SHA-256.

A canonical run starts from an empty `WORK`. If an NDK is already there, it is used only if this script unpacked it from the pinned zip.

## The checks

- **`compare.py`** fails closed. Each of these is a failure, never a skip:
  - a missing library;
  - a missing, extra or malformed line in a `SHA256SUMS`;
  - a hash that differs from the record;
  - two builds that differ from each other.
- **`native-libs.yml`** runs both builders and then `compare.py` on both. It runs:
  - from `ci.yml` whenever the native sources, `.gitmodules`, `android/native/`, `android/build-env/` or the workflows that build and gate them change, and "ci passed" needs it then;
  - weekly;
  - by hand;
  - from `release.yml`, which rebuilds before anything is signed.
- **`native-libs-publish.yml`** runs by hand.
  - It runs `native-libs.yml`, then hands the eight files over as the artifact `native-libs-publish`, under the names the app fetches, with `SHA256SUMS` and `BUILD-INFO.txt`.
  - On `main` it also attests them (build provenance) and adds the Sigstore bundle.
  - No token in it can publish.

## Recording new hashes

The per-library scripts' `--install` no longer records Android hashes. When a source or a pin changes:

1. Push the change, and run **Actions → native libraries** on the branch itself. A pull request's run builds GitHub's temporary merge commit, which can't be fetched once the pull request closes, so the record must come from a run of the branch, whose commit stays. That run fails, and its log lists each builder's eight hashes.
2. When both builders agree, put those hashes in `android/native/domovoi-{tor,calls}/SHA256SUMS`. Put the runner's `tor/BUILD-INFO.txt` and `calls/BUILD-INFO.txt` (from the job's artifact `native-libs-runner`) in `android/native/domovoi-{tor,calls}/BUILD-INFO.txt`.
3. Push again. The job must now pass.

`domovoi/tests/test_native_canonical.py` holds the Android and iPhone records to the same source trees, and to this commit's.

**What this proves, and what it doesn't.** The check proves that the recorded hashes are what this commit's recipe builds, on two unlike machines. A change to the recipe together with the hashes still passes. So every change to `native/canonical/`, the two `build-android.sh` files, `pins.sh` or `android/native/*/SHA256SUMS` needs the owner's eye.

## Publishing

The owner does this by hand. No workflow holds a token for `domovoi-models`.

1. Run **Actions → native libraries, publish** on the branch with the new hashes, and download its artifact `native-libs-publish`.
2. Create a **new** release in `coders-farm-official/domovoi-models`, for example `domovoi-tor-arti-0.49.0-pq1-linux1` and `domovoi-calls-1.0.2-linux1`. Upload `tor/*` and `calls/*` respectively. A published release is never replaced; the Mac-built releases stay, because app 1.6.0 pins them.
3. Point `domovoiTorRelease` and `domovoiCallsRelease` in `android/app/build.gradle.kts` at the new releases.
4. After the merge, run the publish workflow again **on main**. It rebuilds the same bytes and attests them. Add its `domovoi-native-libs.intoto.jsonl` to both releases, beside the files.

**Checking a file.** The attestation's certificate names the workflow and the ref it ran on. A run dispatched from another branch takes that branch's copy of the workflow, so a verifier must ask for both:

```bash
gh attestation verify libdomovoi_tor-arm64-v8a.so \
  --repo coders-farm-official/domovoi \
  --signer-workflow coders-farm-official/domovoi/.github/workflows/native-libs-publish.yml \
  --source-ref refs/heads/main
```

Or rebuild it: `native/canonical/build.sh all` at the commit `BUILD-INFO.txt` names, then `sha256sum`.

## The iPhone

The iPhone's `DomovoiTor.xcframework` and `DomovoiCalls.xcframework` are still built on the Mac (`build-ios.sh`), from the same source commit. Nobody else can reproduce them today. Only the Android files are canonical in the sense above.

## What differed on the Mac

The 2026-12-18 diagnostic compared Linux builds with the published Mac-built files:

- **`libdomovoi_calls.so`:** only the GNU build-id differs. The code and data are identical. The build-id is computed before `llvm-strip`, over symbols that stripping removes.
- **`libdomovoi_tor.so`:** the code differs.
  - Its `.comment` shows that a second build of the NDK's clang took part on the Mac. Beside the r29 clang 21.0.0 that both sides record (`+pgo, +bolt, +lto, +mlgo`, the ident of the prebuilt objects in the NDK), the Mac file also names the **macOS-hosted** r29 clang: the same version and LLVM commit 5e96669f, built `-bolt, -mlgo`. It compiled the C parts of the Mac's Tor library. On Linux the Linux-hosted clang did, whose ident is the same as the prebuilt objects'. The linker line differs only in the path where Google built LLD. Nothing else is in either file's `.comment` for arm64-v8a and armeabi-v7a, the two ABIs the diagnostic printed: for both, the section sizes add up exactly to the idents listed (armeabi-v7a adds the clang 17 line on both sides). The x86 files are held to the same allow-list by the check.
  - **That explains the `.comment`, not the code.** The calls library is C, compiled by the same two host builds of clang, and its code came out identical. So the Tor code difference lies elsewhere, most likely on the Rust side (rustc's output can depend on the host it runs on). What is **shown**, and what is **inferred**:
  - Shown: the same sources (the source trees both records name); the same toolchain versions (NDK r29 clang 21.0.0 at LLVM 5e96669f, rustc 1.100.1 at 20ddd017); and the same crates at the same versions. The crate paths compiled into each file (under the remapped `/cargo/registry` prefix) list **141 crates on both sides, for both arm64-v8a and armeabi-v7a, with none on one side only** (diagnostic run 50410608608).
  - The features: the Tor crate is a single package on edition 2021, so cargo uses its newer feature resolver, under which the features of the target's dependencies don't depend on the host. Both records name the same `Cargo.toml` and `Cargo.lock`, so by cargo's rules the Mac's list can't differ from Linux's (`cargo tree -e features --target aarch64-linux-android`, the same run, shows Linux's).
  - Inferred, not demonstrated: the code is laid out differently because rustc's output depends on the host it runs on. That is the likely cause, not the only candidate: settings on the Mac itself (a user-level cargo config, `RUSTFLAGS`) would also change the code and can't be checked from here. It doesn't affect the canonical files, whose build environment is the controlled one. Cargo's metadata hash takes in rustc's verbose version, which names the host. That changes symbol hashes and with them the order of code and merged strings: the one-sided strings in the diagnostic are mostly the same text in a different merged order.
  - The Tor library's correctness doesn't rest on matching the Mac's. It rests on the known-answer vectors through the JNI and the hybrid handshake on a real phone (`android/scripts/hybrid-kem-emulator.sh`), which stay required.
- **The guard:** `compare.py` allows, per library and ABI, only the pinned toolchains' idents in a canonical library's `.comment`. The NDK r29 clang and LLD (linux-x86_64) and rustc 1.100.1 are allowed everywhere. NDK r26's clang 17 is allowed only on armeabi-v7a, where Rust's prebuilt std brings it. Any other ident fails: the Mac's `-bolt, -mlgo` clang, a runner's own `cc`, or another NDK on the runner. A Tor library must also name the clang, LLD and rustc lines, so a change to stripping can't switch the guard off. The calls library carries no `.comment` (it is stripped), so the guard checks nothing there. What covers calls is that two unlike hosts make the same bytes.
