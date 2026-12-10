/// The licence rule for every Swift package the app links, decided by hand.
///
/// Android builds its licences card from Gradle's dependency graph
/// (`licences/maven.json`) and holds it with `OpenSourceLicencesTest`. Swift
/// packages carry no licence metadata at all, so there is nothing to read
/// from the build: the list below IS the decision, and the test beside it
/// fails when `Package.resolved` names a package this list does not, or names
/// one whose licence is not permissive, or names anything that does
/// analytics, advertising or crash reporting.
///
/// Adding a package means reading its licence at the source and adding its
/// rule here, and adding it to `ios/licences/README.md`. That is the whole
/// procedure.
public struct LicenceRule: Equatable, Sendable {
    /// What the licences card calls it.
    public let title: String
    /// The identities SwiftPM writes into `Package.resolved`, lowercased.
    /// SwiftPM derives an identity from the repository name, so
    /// `https://github.com/microsoft/onnxruntime-swift-package-manager` is
    /// `onnxruntime-swift-package-manager`.
    public let identities: [String]
    /// SPDX, read from the project's own licence file.
    public let licence: String
    /// Where it was read.
    public let source: String
    /// Anything the reader needs to know.
    public let note: String?
    /// The notice files the app ships for it, as paths under
    /// `ios/licences/notices/` (bundled into the app as `notices/`): the
    /// licences card's "show …" toggles (`LicencesCard.kt:213`).
    /// `LicencesTests` holds every path to a file that exists.
    public let notices: [String]

    public init(
        title: String,
        identities: [String],
        licence: String,
        source: String,
        note: String? = nil,
        notices: [String] = []
    ) {
        self.title = title
        self.identities = identities
        self.licence = licence
        self.source = source
        self.note = note
        self.notices = notices
    }

    public func matches(identity: String) -> Bool {
        identities.contains(identity.lowercased())
    }
}

public enum Licences {

    /// The licences a package we ship may be under (docs/CONTRIBUTING.md and
    /// the dependency-licence policy): permissive only.
    ///
    /// MPL-2.0 is deliberately NOT here. The policy allows it for unmodified
    /// third-party code compiled into something else — Eigen inside
    /// sherpa-onnx — which reaches the app as a notice to ship, never as a
    /// package of its own.
    public static let permissive: Set<String> = [
        "MIT", "BSD-2-Clause", "BSD-3-Clause", "ISC", "Apache-2.0",
        // A choice of two permissive licences (Arti's, and most Rust crates').
        "MIT OR Apache-2.0",
        // Several permissive licences together: calls from away's native
        // library, Domovoi's own MIT code with libsodium (ISC), libopus
        // (BSD-3-Clause), libuv (MIT) and libudx (Apache-2.0) built in.
        "MIT AND ISC AND BSD-3-Clause AND Apache-2.0",
    ]

    /// Never in this app, whatever its licence: the privacy card says the app
    /// does no analytics, carries no advertising and reports no crashes to
    /// anyone. Matched against a package's identity and its repository URL.
    public static let never: [String] = [
        "firebase", "crashlytics", "fabric", "sentry", "bugsnag", "datadog",
        "amplitude", "mixpanel", "appsflyer", "adjust", "braze", "onesignal",
        "segment", "analytics", "google-analytics", "googleads", "admob",
        "applovin", "facebook-ios-sdk", "newrelic", "instabug", "embrace",
        "countly", "matomo", "posthog", "smartlook", "logrocket", "raygun",
        "rollbar", "appcenter", "flurry", "kochava", "singular", "tenjin",
    ]

    /// Every package the app may link, with the licence read from its own
    /// licence file on 2026-10-21 (plan section 3). ONNX Runtime is linked
    /// since batch 2026-11-14 (room mode); the others arrive with the batch
    /// that actually adds them (``systemSettingsLinkedIdentities``).
    public static let rules: [LicenceRule] = [
        LicenceRule(
            title: "LiteRT-LM (the phone assistant's model runtime)",
            identities: ["litert-lm"],
            licence: "Apache-2.0",
            source: "github.com/google-ai-edge/LiteRT-LM",
            note: "Ships CLiteRTLM.xcframework, a binary: at each pin, list what is "
                + "compiled into it and carry its THIRD_PARTY_NOTICE."
        ),
        // Linked, 1.24.2 (Package.swift). The title and the note are what the
        // licences card draws, so they are written for the person reading it,
        // as Android's row is (`LicencesCard.kt:81`). Its LICENSE and its
        // ThirdPartyNotices.txt were taken from microsoft/onnxruntime at
        // v1.24.2 on 2026-11-14 and ship in the app; the notices name what is
        // compiled in, Eigen (MPL-2.0, unmodified) among them, which the
        // policy allows only as a notice shipped with the app, as here.
        LicenceRule(
            title: "ONNX Runtime 1.24.2",
            identities: ["onnxruntime-swift-package-manager"],
            licence: "MIT",
            source: "github.com/microsoft/onnxruntime",
            note: "Copyright (c) Microsoft Corporation. Runs room mode's wake word and voice "
                + "detection on this phone. Compiled in: the parts its third-party notice "
                + "lists, Eigen (MPL-2.0, unmodified) among them.",
            notices: ["onnxruntime/LICENSE", "onnxruntime/ThirdPartyNotices.txt"]
        ),
        // Linked since 1.5.0 (away chat): ios/Vendor/domovoi-tor, the static
        // library native/domovoi-tor/build-ios.sh builds from the shared Rust
        // crate, Arti 2.9.0 and the crates Cargo.lock pins. Its notice is
        // every one of those crates' own licence files, written by
        // native/domovoi-tor/third_party_licences.py --ios (the same
        // generator as Android's). One crate is MPL-2.0, option-ext,
        // unmodified and compiled in, which the policy allows as a shipped
        // notice, as Eigen's is; one is under the Unlicense alone,
        // async_executors 0.7.0 (the owner's yes, 2026-11-28), credited beside it.
        LicenceRule(
            title: "Arti 2.9 (arti-client 0.49.0), the Tor Project's Tor in Rust",
            identities: ["domovoi-tor"],
            licence: "MIT OR Apache-2.0",
            source: "gitlab.torproject.org/tpo/core/arti",
            note: "Chat from away: reaches your house's onion over Tor, only while that chat is open "
                + "(native/domovoi-tor). Built in: 430 Rust crates, nearly all MIT or Apache-2.0; ring "
                + "(Apache-2.0 AND ISC), SQLite (public domain), Zstandard (BSD-3-Clause), the Unicode tables "
                + "(Unicode-3.0), a few under ISC, Zlib, BSD or CC0, one under the Unlicense "
                + "(async_executors 0.7.0), and one under MPL-2.0, unmodified (option-ext). Each crate's own "
                + "licence files are in the notice.",
            notices: ["domovoi-tor/THIRD-PARTY-LICENSES.txt"]
        ),
        // Linked since 1.6.0 (calls from away): ios/Vendor/domovoi-calls, the
        // static library native/domovoi-calls/build-ios.sh builds. Its notice
        // is native/domovoi-calls/THIRD-PARTY-LICENSES.txt (written by its
        // third_party_licences.sh from each library's own licence files at
        // its pin), copied unchanged.
        LicenceRule(
            title: "domovoi-calls 1.0.0 (libsodium 1.0.21, libopus 1.5.2, libuv 1.51.0, libudx)",
            identities: ["domovoi-calls"],
            licence: "MIT AND ISC AND BSD-3-Clause AND Apache-2.0",
            source: "native/domovoi-calls (github.com/coders-farm-official/domovoi)",
            note: "Calls from away: the direct link to your house and the call's sound. Domovoi's own code (MIT) "
                + "with libsodium (ISC), libopus (BSD-3-Clause), libuv (MIT) and libudx (Apache-2.0) built in, "
                + "unmodified. Each library's own licence files are in the notice.",
            notices: ["domovoi-calls/THIRD-PARTY-LICENSES.txt"]
        ),
        LicenceRule(
            title: "ZIPFoundation (.docx and .xlsx are ZIP files)",
            identities: ["zipfoundation"],
            licence: "MIT",
            source: "github.com/weichsel/ZIPFoundation",
            note: "Owner answer Q7. Only if we do not write our own reader on "
                + "Apple's Compression framework."
        ),
        LicenceRule(
            title: "sherpa-onnx (only if the speech fallback is needed)",
            identities: ["sherpa-onnx"],
            licence: "Apache-2.0",
            source: "github.com/k2-fsa/sherpa-onnx",
            note: "Built on the Mac from a commit after PR #4055, TTS off. NEVER the "
                + "prebuilt v1.13.8 iOS xcframeworks: they merge in espeak-ng, GPL-3.0. "
                + "Its compiled-in parts need their own notices: Eigen (MPL-2.0, "
                + "unmodified), nlohmann/json (MIT), kaldi parts and simple-sentencepiece "
                + "(Apache-2.0), KISS FFT (BSD-3-Clause)."
        ),
    ]

    public static func rule(for identity: String) -> LicenceRule? {
        rules.first { $0.matches(identity: identity) }
    }

    /// Whether `text` (a package identity or a repository URL) names
    /// something in ``never``.
    public static func isForbiddenKind(_ text: String) -> Bool {
        let lower = text.lowercased()
        return never.contains { lower.contains($0) }
    }
}
