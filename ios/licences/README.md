# Licences: the rule, and every part the iPhone app may use

Same rule as the rest of Domovoi (`docs/CONTRIBUTING.md` and the dependency
licence policy), restated here because Swift packages carry no licence
metadata at all, so nothing in the build can work it out for us.

## The rule

- **Allowed:** MIT, BSD-2-Clause, BSD-3-Clause, ISC, Apache-2.0.
- **MPL-2.0:** only for unmodified third-party code compiled into something
  else — Eigen inside sherpa-onnx and ONNX Runtime, and option-ext inside
  Arti — and then its notice ships with the app. Never the licence of a
  package we add ourselves.
- **Never:** GPL, AGPL or LGPL, in any version.
- **Never, whatever the licence:** anything that does analytics, advertising
  or crash reporting. The privacy card says this app does none of those, and
  that has to stay true.
- **Prefer Apple's own frameworks.** They are part of the OS, like Android's
  own APIs, and are not dependencies we ship.

**Adding a package means four things, in this order:** read its licence at
its own source (not at a package index), add a `LicenceRule` in
`ios/Packages/DomovoiKit/Sources/DomovoiKit/Licences.swift` (with the notice
files it ships), put those notices under `notices/<package>/` here (the app
bundles that folder as `notices/` and the licences card opens each one), and
add its row below and its identity to `systemSettingsLinkedIdentities`.
`LicencesTests` fails until all of them are done.

## The parts

Each licence below was read from the project's own licence file on 2026-10-21
(plan section 3). **Linked today: ONNX Runtime 1.24.2** (batch
2026-11-14, room mode; DomovoiKit's `Package.swift`) **and Arti 2.9.0**
(away chat's Tor, 1.5.0; `ios/Vendor/domovoi-tor`) **and domovoi-calls
1.0.0** (calls from away, 1.6.0; `ios/Vendor/domovoi-calls`). Each other row arrives
for real in the batch that adds the package.

| Part | Licence | Shipped? | Where it was read |
|---|---|---|---|
| Apple's frameworks (SwiftUI, AVFoundation, MediaPlayer, CryptoKit, Network, Security, PDFKit, PhotosUI, AlarmKit, ActivityKit, WidgetKit, App Intents, CarPlay, MetricKit) | Part of the OS | No | — |
| LiteRT-LM (`litert-lm`), the phone assistant's model runtime | Apache-2.0 | Yes | github.com/google-ai-edge/LiteRT-LM |
| ONNX Runtime 1.24.2 (`onnxruntime-swift-package-manager`, exact pin) | MIT | **Yes, linked** (about 20.5 MB of the app binary uncompressed, 7.2 MB compressed; measured 2026-11-14) | github.com/microsoft/onnxruntime-swift-package-manager at tag 1.24.2 (`b7fb7f7d`); its binary target `pod-archive-onnxruntime-c-1.24.2.zip`, SHA-256 `f7100a99…600b54`, with ios-arm64, ios-arm64_x86_64-simulator and macos-arm64_x86_64 slices. Notices shipped: `notices/onnxruntime/LICENSE` and `ThirdPartyNotices.txt`, from microsoft/onnxruntime at v1.24.2; they list what is compiled in, Eigen (MPL-2.0, unmodified) among them |
| Arti 2.9.0 (`domovoi-tor`: arti-client 0.49.0, exact pin), away chat's Tor | MIT OR Apache-2.0 | **Yes, linked** (iOS only: `DomovoiTor.xcframework`, built from `native/domovoi-tor` by its `build-ios.sh`, published on the `domovoi-tor-arti-0.49.0-pq1` release of coders-farm-official/domovoi-models; `ios/Vendor/domovoi-tor` fetches it and checks its SHA-256) | gitlab.torproject.org/tpo/core/arti, and each of the 436 crates `Cargo.lock` pins for the iOS targets: `native/domovoi-tor/third_party_licences.py --ios` writes `notices/domovoi-tor/THIRD-PARTY-LICENSES.txt` from each crate's own licence files (run it again after any `Cargo.lock` change). Nearly all MIT or Apache-2.0; ring (Apache-2.0 AND ISC), SQLite (public domain), Zstandard (BSD-3-Clause), the Unicode tables (Unicode-3.0), a few ISC, Zlib, BSD or CC0; **one MPL-2.0 crate, option-ext 0.2.0, unmodified and compiled in**, which the rule above allows as a shipped notice; **one under the Unlicense alone, async_executors 0.7.0** (the owner's yes, 2026-11-28), credited on the card beside option-ext. sysinfo 0.38.4 (MIT) is built from `native/domovoi-tor/vendor/` with a one-line iOS fix, its LICENSE kept |
| domovoi-calls 1.0.2 (`domovoi-calls`; the iPhone's release is `-apple1`), calls from away's native library | MIT AND ISC AND BSD-3-Clause AND Apache-2.0 | **Yes, linked** (iOS only: `DomovoiCalls.xcframework`, built from `native/domovoi-calls` by its `build-ios.sh`; SwiftPM fetches it from the published `domovoi-calls-1.0.2` release of coders-farm-official/domovoi-models and checks its checksum; `DOMOVOI_CALLS_XCFRAMEWORK` names a local build instead, Debug only) | Domovoi's own code (MIT) with, at exact commits: libsodium 1.0.21 (ISC, github.com/jedisct1/libsodium), libopus 1.5.2 (BSD-3-Clause, github.com/xiph/opus), libuv 1.51.0 (MIT, github.com/libuv/libuv; the iPhone's build compiles its `src/unix/udp.c` with one small patch, `native/domovoi-calls/patches/libuv-darwin-no-sendmsg_x.patch`, that removes Apple's undeclared sendmsg_x/recvmsg_x calls; parts under the licences in its LICENSE-extra) and libudx (Apache-2.0, github.com/holepunchto/libudx). `native/domovoi-calls/third_party_licences.sh` writes `THIRD-PARTY-LICENSES.txt` from each library's own licence files; it is copied unchanged to `notices/domovoi-calls/` (copy it again whenever a pin moves) |
| ZIPFoundation (`zipfoundation`), for .docx and .xlsx | MIT | Yes, if chosen (owner answer Q7) | github.com/weichsel/ZIPFoundation |
| sherpa-onnx (`sherpa-onnx`) | Apache-2.0 | Only if the speech fallback is needed | github.com/k2-fsa/sherpa-onnx |
| XcodeGen | MIT | No — a build tool on the Mac | github.com/yonaskolb/XcodeGen |
| Gemma 4 E2B (`.litertlm`), Silero VAD, Moonshine, Piper voices | Apache-2.0, MIT, MIT, public domain | Downloaded, as on Android | Same pins and hashes as Android |
| openWakeWord models | Served by the household's own server | Not by us | As on Android |
| Fonts | The system font (SF) | No | Nothing bundled, as on Android |
| Icons | SF Symbols | No | Apple's licence covers them in apps on Apple platforms; the cat glyph is ours |

**Not used:** espeak-ng (GPL-3.0), any analytics, advertising or
crash-reporting SDK, CocoaPods (Swift Package Manager is enough), Firebase,
and Tuist (mostly MIT, but its repository holds AGPL parts).

## Two things not to get wrong

### sherpa-onnx's prebuilt iOS xcframeworks are never used

The xcframeworks attached to **sherpa-onnx v1.13.8** merge in **espeak-ng,
which is GPL-3.0**. Using them would put GPL code in an App Store binary.
They are not an option, not for a quick test, not for a spike.

If we need sherpa-onnx, it is **built on the Mac** from a pinned commit
**after PR #4055** (which removed espeak-ng and piper-phonemize from the
project, merged 2026-10-20), or from its own `build-ios-no-tts.sh`, with TTS
off, against the **same** ONNX Runtime the app links — two copies of ONNX
Runtime in one app would clash — and with the same "no espeak strings in the
output" check the Android build has.

Its compiled-in parts need their own notices, as on Android: Eigen (MPL-2.0,
unmodified), nlohmann/json (MIT), kaldi parts and simple-sentencepiece
(Apache-2.0), KISS FFT (BSD-3-Clause).

### We probably do need sherpa-onnx after all

The plan's section 2.2 recommended Apple's on-device speech first, which would
have meant no sherpa-onnx at all. **Owner answer Q12 went the other way:** our
own Moonshine, on ONNX Runtime, pinned, the same model Android uses, for the
same trust reasons as Gemma. Moonshine is how Android runs it through
sherpa-onnx, so the fallback is now the plan — and the paragraph above is not
a footnote, it is the build instruction.

Spike A0 measures Moonshine on the owner's iPhone 14.
