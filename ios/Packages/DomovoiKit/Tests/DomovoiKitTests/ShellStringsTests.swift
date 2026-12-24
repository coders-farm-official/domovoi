import XCTest
@testable import DomovoiKit

/// Every user-facing string of the shell, checked **against the Kotlin
/// itself** rather than against a second copy of it.
///
/// The words that are written-out constants are checked on every pull
/// request by `domovoi/tests/test_ios_words_match_android.py`; here are the
/// sentences only Swift can put together.
///
/// The point of this file is the one failure it is for: an em dash typed as a
/// hyphen, an ellipsis typed as three dots, a middle dot typed as a bullet, a
/// curly quote typed straight, a leading space dropped. A test that compared
/// two Swift literals could not see any of that, so this one reads
/// `android/.../*.kt` off disk at test time — the way `LicencesTests` reads
/// `ios/licences/README.md` — pulls every string literal out of them, and
/// asks whether ours is one of them.
///
/// **"One of them", not "in there", since 2026-10-29.** It used to ask
/// whether ours appeared *somewhere* in the Kotlin's strings, which proves
/// only that ours is a subset: a review cut the second sentence off
/// `ShellStrings.localSettingsSub` and the suite stayed green. A plain string
/// now has to match a Kotlin string end to end
/// (``assertKotlinSaysWhole(_:_:file:line:)``), and the concatenated haystack
/// is kept for the fragments that honestly are fragments — the pieces either
/// side of an interpolated value.
///
/// ### How the haystack is built
///
/// Kotlin writes a long sentence as several adjacent literals, joined with
/// `+`, with `append(…)`, or as separate arguments. So the haystack is **every
/// string literal in the file, decoded and concatenated in source order with
/// nothing between them**. Adjacent literals in the source are therefore
/// adjacent in the haystack, whatever joined them, and a sentence spread over
/// four lines is found whole. Comments are skipped, so KDoc prose cannot
/// satisfy an assertion.
///
/// The cost is that two unrelated neighbouring literals could in principle
/// form a match. `testTheHaystackCanFail` is the guard: it asserts that a
/// hyphen where an em dash belongs, and three dots where an ellipsis belongs,
/// are **not** found.
///
/// ### Where it is deliberately coarse
///
/// A string with an interpolation in it is checked in pieces, split on a
/// sentinel put where the value goes. Pieces shorter than 8 characters are
/// skipped: they are the punctuation around a value and would match anything.
/// A string with a branch in it (`identityChangedText`, `trustBody`,
/// `tokenTroubleHint`) is checked clause by clause instead, because the two
/// branches' literals sit side by side in the Kotlin and a whole rendering of
/// one branch runs into the other.
final class ShellStringsTests: XCTestCase {

    // MARK: - reading the Kotlin

    /// This file is at `ios/Packages/DomovoiKit/Tests/DomovoiKitTests/`, so
    /// the repository root is six directories up. The same walk
    /// `LicencesTests` makes.
    static let repositoryRoot: URL = {
        var url = URL(fileURLWithPath: #filePath)
        for _ in 0..<6 { url = url.deletingLastPathComponent() }
        return url
    }()

    private static let kotlinFiles = [
        "ui/shell/AppShell.kt",
        "ui/shell/ServerPicker.kt",
        "ui/shell/IdentityChanged.kt",
        "ui/shell/ShellMode.kt",
        "ui/shell/TokenTroubleScreen.kt",
        "ui/shell/ContainerBanner.kt",
        "ui/shell/RouteNotes.kt",
        "ui/shell/ForgetServer.kt",
        "ui/screens/settings/SettingsScreen.kt",
        "ui/screens/settings/PairingScreen.kt",
        "ui/screens/settings/PhoneBarPanel.kt",
        "ui/screens/settings/LocalSettingsScreen.kt",
        "ui/screens/settings/DeveloperOptionsSection.kt",
        "ui/screens/settings/ConnectionPanel.kt",
        // Settings → Privacy → Keep voice history (1.5.0).
        "ui/screens/settings/KeepVoiceHistoryPanel.kt",
        "alerts/ContainerIncidents.kt",
        // Home's header (I1-D part 1). The rest of `ui/screens/home/` comes
        // with part 2's sections.
        "ui/screens/home/HomeSections.kt",
        "ui/screens/home/HomeModels.kt",
        // **`HomeScreen.kt` is here for one literal**: `"domovoi"`, the
        // header's fallback name, whose source is `HomeScreen.kt:390`.
        // Without this file the assertion passed on `AppShell.kt:891` and
        // `ConnectionPanel.kt:498` — two unrelated literals that happen to be
        // the same word — so it read as evidence of a match it had not made.
        // Part 2 adds the rest of this file's strings with its sections.
        "ui/screens/home/HomeScreen.kt",
        // Part 2: the health checks and the two formatters a row draws.
        "ui/screens/home/HealthChecks.kt",
        "ui/components/Format.kt",
        // Part 3a: the toasts of the four writes, which live with the calls.
        "ui/screens/home/HomeIo.kt",
        // Update notices (1.5.0): the Home row's words.
        "ui/screens/home/HomeUpdateNotice.kt",
        // I1-H part 1: Chat. All six files, because Chat's words are spread
        // across all six — the list's in `ChatHome.kt`, the constants in
        // `ChatPlace.kt`, the conversation's in `ChatScreen.kt`, the server
        // place's own in `ServerChatPlace.kt`, and the two refusals in
        // `ChatErrors.kt` and `AiOffRefusal.kt`.
        "ui/screens/chat/ChatPlace.kt",
        "ui/screens/chat/ChatHome.kt",
        "ui/screens/chat/ChatScreen.kt",
        "ui/screens/chat/ChatErrors.kt",
        "ui/screens/chat/AiOffRefusal.kt",
        "ui/screens/chat/ServerChatPlace.kt",
        // Private chats (1.5.0): the delete wording moved here from
        // ServerChatPlace.kt, with the §2.5 strings.
        "ui/screens/chat/ChatPrivacy.kt",
        // "This is me" (CLAIM unit, 2026-11-14): the claim's toasts live
        // with `claimHere`, which `ConnectionPanel.kt` calls.
        "ui/screens/people/ThisPhone.kt",
        "listens/ListeningHistory.kt",
    ]

    /// Every literal in every file above, decoded, concatenated per file.
    ///
    /// **Only for the checks that are honestly about a fragment**: a piece of
    /// a string with a value interpolated into the middle of it, where the
    /// edges are all there is to compare. A whole string is checked against
    /// ``wholeStrings`` instead — see ``assertKotlinSaysWhole(_:_:file:line:)``.
    private static let haystack: String = {
        let base = repositoryRoot.appendingPathComponent("android/app/src/main/java/com/domovoi/app")
        return kotlinFiles.map { name -> String in
            let url = base.appendingPathComponent(name)
            guard let text = try? String(contentsOf: url, encoding: .utf8) else { return "" }
            // A sentinel between files so a fragment cannot be satisfied by
            // the end of one file plus the start of the next.
            return literals(in: text).map(\.value).joined() + "\u{0}"
        }.joined()
    }()

    /// Every **complete** string the Kotlin writes down: each literal joined
    /// to its neighbours exactly as the source joins them with `+`, and
    /// nothing else.
    ///
    /// This is the set a whole string is looked up in, and the difference
    /// from ``haystack`` is the whole point of the 2026-10-29 fix. A
    /// containment test on the haystack proves that ours is a **subset** of
    /// what the Kotlin says: cut the second sentence off
    /// `ShellStrings.localSettingsSub` and the suite stayed green, because the
    /// first sentence is still in there. Every one of those assertions had the
    /// hole — a dropped trailing clause, or a sentence shortened at either
    /// edge, was invisible.
    ///
    /// A whole-string lookup has to match a literal from its first character
    /// to its last, so a truncation at either end fails unless it lands
    /// exactly on a `+` boundary in the Kotlin *and* the remainder is itself a
    /// complete group — which is why the groups are built by concatenation
    /// rather than by letting any sub-run count.
    private static let wholeStrings: Set<String> = {
        var out: Set<String> = []
        for file in sources {
            var group = ""
            for (index, piece) in file.enumerated() {
                if index > 0 && !piece.joinsPrevious {
                    out.insert(group)
                    group = ""
                }
                group += piece.value
            }
            if !file.isEmpty { out.insert(group) }
        }
        return out
    }()

    /// Each file's literals, in source order, read once.
    private static let sources: [[Literal]] = {
        let base = repositoryRoot.appendingPathComponent("android/app/src/main/java/com/domovoi/app")
        return kotlinFiles.map { name in
            let url = base.appendingPathComponent(name)
            guard let text = try? String(contentsOf: url, encoding: .utf8) else { return [] }
            return literals(in: text)
        }
    }()

    /// One Kotlin string literal, and whether the source joins it to the
    /// literal before it with `+` — which is how Kotlin writes a sentence too
    /// long for one line, and the only way two literals become one string.
    struct Literal {
        let value: String
        let joinsPrevious: Bool
    }

    /// Pull every double-quoted Kotlin string literal out of `source`, in
    /// order, with its escapes decoded, and with each one carrying whether the
    /// source joins it to the one before it. Line and block comments are
    /// skipped; a `//` inside a literal is not a comment.
    ///
    /// **`joinsPrevious`** is true when everything between the previous
    /// literal's closing quote and this one's opening quote is whitespace and
    /// a single `+`. That is Kotlin's only way of making two literals one
    /// string, and it is what lets a sentence written over four lines be
    /// matched whole. Anything else between them — a comma, a `)`, an
    /// `append(`, an identifier — means two different strings, and they are
    /// kept apart. A `+` with a line comment after it still joins: Kotlin
    /// reads it as one string, and a128ef06 writes the Rooms words that way.
    ///
    /// Kotlin's raw strings (`"""…"""`) are read as raw: no escape decoding,
    /// which is what raw means. None of the files above uses one for a
    /// user-facing string, so this is for completeness rather than for a case
    /// that exists.
    private static func literals(in source: String) -> [Literal] {
        var out: [Literal] = []
        let chars = Array(source)
        var i = 0
        /// Where the previous literal ended; nil before the first one.
        var previousEnd: Int?
        func joins(_ start: Int) -> Bool {
            guard let previousEnd, previousEnd <= start else { return false }
            // A line comment between the `+` and the next literal is still
            // one string in Kotlin (a128ef06's Rooms words have one), so
            // it is taken out of the gap before the gap is judged.
            let code = String(chars[previousEnd..<start])
                .split(separator: "\n", omittingEmptySubsequences: false)
                .map { line -> Substring in
                    guard let comment = line.range(of: "//") else { return line }
                    return line[..<comment.lowerBound]
                }
                .joined(separator: "\n")
            return code.trimmingCharacters(in: .whitespacesAndNewlines) == "+"
        }
        while i < chars.count {
            let c = chars[i]
            if c == "/" && i + 1 < chars.count && chars[i + 1] == "/" {
                while i < chars.count && chars[i] != "\n" { i += 1 }
                continue
            }
            if c == "/" && i + 1 < chars.count && chars[i + 1] == "*" {
                i += 2
                while i + 1 < chars.count && !(chars[i] == "*" && chars[i + 1] == "/") { i += 1 }
                i = min(i + 2, chars.count)
                continue
            }
            guard c == "\"" else { i += 1; continue }
            let start = i
            // A raw string?
            if i + 2 < chars.count && chars[i + 1] == "\"" && chars[i + 2] == "\"" {
                i += 3
                var raw = ""
                while i + 2 < chars.count
                    && !(chars[i] == "\"" && chars[i + 1] == "\"" && chars[i + 2] == "\"") {
                    raw.append(chars[i])
                    i += 1
                }
                i = min(i + 3, chars.count)
                out.append(Literal(value: raw, joinsPrevious: joins(start)))
                previousEnd = i
                continue
            }
            i += 1
            var value = ""
            while i < chars.count && chars[i] != "\"" {
                if chars[i] == "\\" && i + 1 < chars.count {
                    switch chars[i + 1] {
                    case "n": value.append("\n")
                    case "t": value.append("\t")
                    case "r": value.append("\r")
                    default: value.append(chars[i + 1])
                    }
                    i += 2
                } else {
                    value.append(chars[i])
                    i += 1
                }
            }
            i += 1
            out.append(Literal(value: value, joinsPrevious: joins(start)))
            previousEnd = i
        }
        return out
    }

    // MARK: - the nav regroup, before this tree's Kotlin has it

    /// Whether this checkout's `SettingsScreen.kt` is still the one from
    /// **before** Android's nav regroup (commit adb2ad06): it still declares
    /// `RoomsAndDevices("rooms-and-devices", …)`.
    ///
    /// **The iOS branch is cut before the regroup.** The port lands on
    /// wf/ios-b-all, whose `android/` is main from before it, and the Android
    /// files are deliberately not copied onto an iOS branch. So until main is
    /// merged in, the Kotlin this file reads cannot say "Household" or
    /// People's sentence, and ``testEverySettingsSectionMatchesTheKotlin()``
    /// pins exactly those fields — the Household group's label, key and
    /// aliases, and the People section's label, key, sub and words — one by
    /// one against adb2ad06's literals instead.
    ///
    /// It keys on the **old** marker being present, not the new one being
    /// absent: the day the merge brings the regroup, the old declaration is
    /// gone, this is false, and every field is read from the Kotlin again —
    /// so a reformatted Kotlin fails loudly rather than leaving the pins on
    /// for ever (NewsStringsTests' shape).
    private static let kotlinPredatesTheNavRegroup: Bool = {
        let url = repositoryRoot.appendingPathComponent(
            "android/app/src/main/java/com/domovoi/app/ui/screens/settings/SettingsScreen.kt"
        )
        let text = (try? String(contentsOf: url, encoding: .utf8)) ?? ""
        return text.contains("RoomsAndDevices(\"rooms-and-devices\"")
    }()

    /// The settings search words NAV-04 (1.6.0, Android a128ef06) added are
    /// on the Android branch that isn't merged into this one yet: while this
    /// branch's Kotlin still has the old Rooms words, the six sections' words
    /// (and App layout's new alias) are pinned against a128ef06's literals
    /// instead (``testEverySettingsSectionMatchesTheKotlin()``). The day the
    /// merge brings them, this is false and the Kotlin is read again.
    private static let kotlinPredatesNav04: Bool = {
        let url = repositoryRoot.appendingPathComponent(
            "android/app/src/main/java/com/domovoi/app/ui/screens/settings/SettingsScreen.kt"
        )
        let text = (try? String(contentsOf: url, encoding: .utf8)) ?? ""
        return text.contains("\"satellite satellites pi speaker microphone room announce wifi\"")
    }()

    /// 1.6.0's Settings sections the Android app may not have yet (Guest
    /// Wi-Fi, built on both apps in parallel): while its `SettingsScreen.kt`
    /// lacks a key, that section is checked against the dashboard's own
    /// words (`web/static/settings.jsx`, its curly apostrophes read
    /// straight, as the Kotlin writes them) instead. The day the Kotlin has it,
    /// the Kotlin is read again.
    private static let kotlinLacks160: Set<String> = {
        let url = repositoryRoot.appendingPathComponent(
            "android/app/src/main/java/com/domovoi/app/ui/screens/settings/SettingsScreen.kt"
        )
        let text = (try? String(contentsOf: url, encoding: .utf8)) ?? ""
        return Set(["guest-wifi"].filter { !text.contains("\"\($0)\"") })
    }()

    /// a128ef06's words, as its `SettingsScreen.kt` writes them.
    private static let nav04Words: [String: String] = [
        "rooms": "satellite satellites pi speaker microphone mic room announce announcement wifi wi-fi "
            + "quiet hours night silent silence do not disturb dnd volume loud sensitivity timers reminders alarms "
            + "drop in intercom call display screen brightness kiosk battery upgrade group groups approve approval "
            + "join use this phone room mode",
        "people": "people person persons family member members household voice voices profile enrolled enrol enroll speaker "
            + "recognize recognise who memory memories forget rename samples conversations denylist",
        "phones-and-browsers": "connection server pair pairing unpair household token phone device devices identity trust whose owner "
            + "shared screen tablet forget name address",
        "voices": "voice speak speaking tts piper pronounce pronunciation say",
        "about": "about version update updates upgrade manual licence licences license licenses open source privacy problem reports "
            + "crash bug feedback",
        "app-layout": "phone bar tabs bottom bar layout menu navigation reorder",
    ]

    // MARK: - the helpers every assertion goes through

    /// **A whole string of ours is a whole string of the Kotlin's.** The
    /// helper every plain string goes through: no interpolation, no branch,
    /// nothing to split — so there is no reason to accept a substring, and
    /// every reason not to (see ``wholeStrings``).
    private func assertKotlinSaysWhole(
        _ string: String,
        _ note: String = "",
        file: StaticString = #filePath,
        line: UInt = #line
    ) {
        if Self.wholeStrings.contains(string) { return }
        // Say which of the two failures it is, because they want different
        // fixes: a wrong character means ours is wrong, and a string the
        // Kotlin only contains means ours has been shortened (or the
        // Kotlin's has grown).
        let shortened = Self.haystack.contains(string)
            ? " — the Kotlin CONTAINS this but does not say exactly this: a clause has been dropped off one end"
            : ""
        XCTFail(
            "not a whole string in the Kotlin: \(debugged(string))\(shortened)"
                + (note.isEmpty ? "" : " — \(note)"),
            file: file,
            line: line
        )
    }

    /// Containment, which is the **weak** one.
    ///
    /// Left for the only subjects it is honest about: a piece of a string with
    /// a value interpolated into it, where the piece genuinely is a fragment
    /// of a Kotlin literal and nothing stronger is available. Every call site
    /// that uses it says which value sits beside the fragment. A plain string
    /// must use ``assertKotlinSaysWhole(_:_:file:line:)``: a containment check
    /// on a plain string cannot see a dropped trailing clause, which is
    /// 2026-10-29's finding F-4.
    private func assertKotlinSays(
        _ fragment: String,
        _ note: String = "",
        file: StaticString = #filePath,
        line: UInt = #line
    ) {
        XCTAssertTrue(
            Self.haystack.contains(fragment),
            "not in the Kotlin: \(debugged(fragment))\(note.isEmpty ? "" : " — \(note)")",
            file: file,
            line: line
        )
    }

    /// Check a rendered string that has values interpolated into it, by
    /// splitting on the sentinel those values were.
    ///
    /// Containment is right here and stays: each piece **is** a fragment of a
    /// Kotlin literal, because the value that follows it is not in the source
    /// at all. What it cannot catch is a clause dropped from an *end* of such
    /// a string, and there is no way for it to: the Kotlin never writes that
    /// string down whole either. The plain strings, which it does write down
    /// whole, go through ``assertKotlinSaysWhole(_:_:file:line:)``.
    private func assertKotlinSaysAround(
        _ rendered: String,
        sentinel: String = "\u{1}",
        file: StaticString = #filePath,
        line: UInt = #line
    ) {
        let pieces = rendered.components(separatedBy: sentinel).filter { $0.count >= 8 }
        XCTAssertFalse(
            pieces.isEmpty,
            "nothing long enough to check in \(debugged(rendered))",
            file: file,
            line: line
        )
        for piece in pieces {
            assertKotlinSays(piece, file: file, line: line)
        }
    }

    /// Show the characters this file exists to protect, so a failure says
    /// which one is wrong.
    private func debugged(_ text: String) -> String {
        "\"" + text
            .replacingOccurrences(of: "\n", with: "\\n")
            .replacingOccurrences(of: "—", with: "<EMDASH>")
            .replacingOccurrences(of: "→", with: "<ARROW>")
            .replacingOccurrences(of: "…", with: "<ELLIPSIS>")
            .replacingOccurrences(of: "·", with: "<MIDDOT>")
            .replacingOccurrences(of: "“", with: "<LQUOTE>")
            .replacingOccurrences(of: "”", with: "<RQUOTE>")
            .replacingOccurrences(of: "’", with: "<RSQUOTE>") + "\""
    }

    private let sentinel = "\u{1}"

    // MARK: - the test that proves this test can fail

    /// **Every** file in the list must exist and must have contributed
    /// literals.
    ///
    /// A per-file check and not a size threshold on the whole haystack: one
    /// renamed file out of fourteen would barely move a total (the measured
    /// total on 2026-10-29 is 13,787 characters, and the smallest file
    /// contributes a few dozen), so a total would let a file go missing and
    /// quietly stop checking its strings. `literals(in:)` returns `[]` for a
    /// file it could not read, which is exactly the silent case.
    func testEveryKotlinFileWasActuallyRead() {
        let base = Self.repositoryRoot.appendingPathComponent("android/app/src/main/java/com/domovoi/app")
        for name in Self.kotlinFiles {
            let url = base.appendingPathComponent(name)
            // `try?` and not `try`: a throwing read stops the loop at the
            // first missing file, so a run that renamed three of them would
            // only name one. Every file is reported.
            let text = (try? String(contentsOf: url, encoding: .utf8)) ?? ""
            XCTAssertFalse(
                Self.literals(in: text).isEmpty,
                "\(name) could not be read, or contributed no string literals at all"
            )
        }
        XCTAssertGreaterThan(Self.haystack.count, 5_000, "the haystack is far smaller than measured")
    }

    /// **The guard on the fix for F-4**: a string shortened at either end is
    /// rejected, where the old containment check accepted it.
    ///
    /// The three subjects are the three shapes the hole had. The first is the
    /// review's own sabotage, so it stays in the suite rather than in a
    /// report: one Kotlin literal with its second sentence cut off. The second
    /// is a `+`-joined sentence with its last clause dropped — the shape a
    /// tidy-up produces. The third is a sentence shortened at the front.
    ///
    /// Each is asserted twice over: the real string passes, the cut one fails.
    /// A test that only checked the cut ones would pass if the lookup were
    /// broken outright.
    func testAShortenedStringIsNotAWholeString() {
        let cases: [(whole: String, cut: String, shape: String)] = [
            (
                ShellStrings.localSettingsSub,
                "This phone's voice and its problem reports.",
                "a single literal with its second sentence cut off (the review's sabotage)"
            ),
            (
                ShellStrings.pairExplanation,
                "This Domovoi asks devices to prove they belong to the household before they can change anything.",
                "a +-joined sentence with its last clause dropped"
            ),
            (
                ShellStrings.settingsSub,
                "in groups. Search to jump straight to a setting.",
                "shortened at the front"
            ),
        ]
        for (whole, cut, shape) in cases {
            XCTAssertTrue(Self.wholeStrings.contains(whole), "the real string: \(debugged(whole))")
            XCTAssertFalse(
                Self.wholeStrings.contains(cut),
                "accepted a shortened string (\(shape)): \(debugged(cut))"
            )
            // And the proof that this is a real tightening: the old check
            // accepted every one of them.
            XCTAssertTrue(
                Self.haystack.contains(cut),
                "this case is not testing anything: containment rejects it too (\(shape))"
            )
        }
    }

    func testTheHaystackCanFail() {
        // An em dash typed as a hyphen.
        XCTAssertFalse(Self.haystack.contains("not on wifi - join your home network"))
        // An ellipsis typed as three dots.
        XCTAssertFalse(Self.haystack.contains("checking..."))
        // A middle dot typed as a bullet.
        XCTAssertFalse(Self.haystack.contains("no server yet • pick one below"))
        // Straight quotes where the Kotlin uses curly ones.
        XCTAssertFalse(Self.haystack.contains("nothing matches \""))
        // A dropped leading space.
        XCTAssertFalse(Self.haystack.contains("|domovoi / local media"))
        // And something that is simply not in the app.
        XCTAssertFalse(Self.haystack.contains("Welcome to Domovoi! Let's get you set up."))
    }

    // MARK: - §7.1 chrome

    /// The two leading spaces are the chrome's spacing, and they are the
    /// easiest thing in this file to lose to a tidy-up.
    func testTheStringsWithTwoLeadingSpacesKeepThem() {
        for s in [
            ShellStrings.localTitleSpacing,
            ShellStrings.statusAvailable,
            ShellStrings.statusOffline,
            ShellStrings.statusLive,
            ShellStrings.defaultBar,
        ] {
            XCTAssertTrue(s.hasPrefix("  "), debugged(s))
            XCTAssertFalse(s.hasPrefix("   "), debugged(s))
        }
    }

    /// **The one deliberate difference in the whole file.** Android's drawer
    /// says `/ android`; ours says `/ iphone`. Asserted both ways so neither
    /// can drift into the other by accident — and flagged in `I1C1-REPORT.md`
    /// as a choice for the owner rather than a transcription.
    func testThePlatformIsTheOneWordThatDiffers() {
        XCTAssertEqual("/ iphone", ShellStrings.platformCrumb)
    }

    // MARK: - §7.2 the picker

    func testThePickerSaysWhatAndroidSays() {
        assertKotlinSaysAround(ShellStrings.scanning(done: 137, total: 254).replacingOccurrences(of: "137/254", with: sentinel))
        assertKotlinSaysAround(
            ShellStrings.nothingAnswered(port: 6369).replacingOccurrences(of: "6369", with: sentinel)
        )
        assertKotlinSaysAround(ShellStrings.couldNotReachDashboard(url: sentinel))
    }

    /// `scanning …` ends in the ellipsis **character**, and the port comes
    /// from the same constant on both phones.
    func testThePickersTwoInterpolations() {
        XCTAssertEqual("scanning 137/254…", ShellStrings.scanning(done: 137, total: 254))
        XCTAssertEqual(6369, Discovery.defaultPort)
        XCTAssertTrue(ShellStrings.nothingAnswered().contains("port 6369"))
    }

    // MARK: - §7.3 the connection dialog

    /// `ServerChoice.reason` and `.title`, which `ShellModeTest` pins on the
    /// Kotlin side too. The middle dot is in two of them.
    func testEveryServerChoiceReasonAndTitleIsTheKotlins() {
        for choice: ServerChoice in [
            .noServer,
            .looking(label: "x"),
            .unreachable(label: "x"),
            .notOurs(label: "x"),
            .coreDown(label: "x"),
            .available(label: "x"),
            .available(label: "x", needsPairing: true),
        ] {
            assertKotlinSaysWhole(choice.reason)
        }
        assertKotlinSaysWhole(ServerChoice.noServer.title)
        XCTAssertTrue(ServerChoice.noServer.reason.contains("·"), "middle dot")
        XCTAssertTrue(
            ServerChoice.available(label: "x", needsPairing: true).reason.contains("·"),
            "middle dot"
        )
    }

    // MARK: - §7.4 the local shell's banners

    func testTheBannersSayWhatAndroidSays() {
        assertKotlinSaysAround(localBanner(for: .looking(label: sentinel), canTrustAgain: false)!)
        assertKotlinSaysAround(localBanner(for: .unreachable(label: sentinel), canTrustAgain: false)!)
        assertKotlinSaysAround(localBanner(for: .coreDown(label: sentinel), canTrustAgain: false)!)
    }

    /// The Connecting screen and the cover over the workspace (2026-11-19).
    func testTheStartUpLinesSayWhatAndroidSays() {
        assertKotlinSaysAround(connectingLine(sentinel))
        assertKotlinSaysAround(lookingCoverTitle(sentinel))
    }

    // MARK: - §7.5 identity changed

    /// Checked clause by clause: the two branches' literals are neighbours in
    /// `IdentityChanged.kt`, so a whole rendering of one runs into the other.
    ///
    /// Five of the six clauses are whole `append(…)` literals, so they are
    /// matched end to end. The first is the only containment check in the
    /// group, and it has to be: its Kotlin literal is
    /// `"…reinstalled. $address answered, but not with "`, so the clause is a
    /// genuine fragment of it. The assertion below that the rendered text
    /// contains `"…reinstalled. A answered, but not with "` is what pins the
    /// other end of it.
    func testTheIdentityChangedBannerSaysWhatAndroidSays() {
        // And every clause is actually in what we render, so the clauses
        // above cannot drift away from the function.
        let yes = identityChangedText(address: "A", canTrustAgain: true)
        let no = identityChangedText(address: "A", canTrustAgain: false)
        XCTAssertTrue(yes.contains("If you're away from home, don't."))
        XCTAssertTrue(no.contains("Settings → Phones & browsers → Trusted servers), then trust and pair it again."))
        for text in [yes, no] {
            XCTAssertTrue(text.contains("This looks like a different Domovoi, or it was reinstalled. A answered, but not with "))
        }
    }

    func testTheTrustAgainDialogSaysWhatAndroidSays() {
        XCTAssertTrue(trustAgainButton.contains("—"), "em dash")
        assertKotlinSaysAround(trustAgainText(pinned: sentinel, now: sentinel))
        assertKotlinSaysAround(trustingAgainToast(address: sentinel))
        XCTAssertTrue(trustingAgainToast(address: "x").contains("—"), "em dash")
    }

    // MARK: - §7.6 the trust dialog

    func testTheTrustDialogSaysWhatAndroidSays() {

        // Each tail begins with a leading space, because the parts are
        // concatenated; without it the sentence runs into the previous one.
        let pinned = ShellStrings.trustBody(name: nil, offersIdentity: true)
        let unpinnable = ShellStrings.trustBody(name: nil, offersIdentity: false)
        XCTAssertTrue(pinned.contains("confirm. The identity above"), debugged(pinned))
        XCTAssertTrue(unpinnable.contains("confirm. This server offers no identity"), debugged(unpinnable))
        // The name is in ASCII double quotes, not curly ones.
        let named = ShellStrings.trustBody(name: "kitchen-box", offersIdentity: true)
        XCTAssertTrue(named.hasPrefix("It calls itself \"kitchen-box\". "), debugged(named))
        XCTAssertFalse(named.contains("“"))
        // A blank name is treated as none (Kotlin's `takeIf { it.isNotBlank() }`).
        XCTAssertEqual(pinned, ShellStrings.trustBody(name: "   ", offersIdentity: true))
    }

    // MARK: - §7.7 the token-trouble card (I1-B's strings, never read off the Kotlin until now)

    func testTheTokenTroubleCardSaysWhatAndroidSays() {
        for trouble: TokenTrouble in [.notRecognised(waitMs: 0), .waiting(waitMs: 125_000)] {
            assertKotlinSaysWhole(tokenTroubleTitle(trouble))
        }
        assertKotlinSaysAround(
            tokenTroubleText(.notRecognised(waitMs: 0), address: sentinel)
        )
        assertKotlinSaysAround(
            tokenTroubleText(.waiting(waitMs: 125_000), address: sentinel)
                .replacingOccurrences(of: "2:05", with: sentinel)
        )
        assertKotlinSaysAround(
            tokenTroubleWaitLine(.notRecognised(waitMs: 38_000))!
                .replacingOccurrences(of: "0:38", with: sentinel)
        )
        assertKotlinSaysAround(
            tokenTroubleWaitLine(.waiting(waitMs: 38_000))!
                .replacingOccurrences(of: "0:38", with: sentinel)
        )
    }

    /// `TokenTroubleTest.theCardSpeaksHouseholdNotDashboard`, ported: the card
    /// never says `429`, never names a header, and never gives the
    /// dashboard's advice.
    func testTheCardSpeaksHouseholdNotDashboard() {
        var copy: [String] = []
        for trouble: TokenTrouble in [
            .notRecognised(waitMs: 0), .notRecognised(waitMs: 125_000),
            .waiting(waitMs: 1), .waiting(waitMs: 53_000),
        ] {
            copy.append(tokenTroubleTitle(trouble))
            copy.append(tokenTroubleText(trouble, address: "192.168.1.30:6369"))
            copy.append(tokenTroubleHint(trouble))
            if let line = tokenTroubleWaitLine(trouble) { copy.append(line) }
        }
        for text in copy {
            XCTAssertFalse(text.contains("429"), "no raw status: \(text)")
            XCTAssertFalse(text.contains("X-Device-Token"), "no header names: \(text)")
            XCTAssertFalse(text.contains("sign in as an admin"), "not the dashboard's advice: \(text)")
        }
    }

    // MARK: - §7.8 the pairing screen

    func testThePairingScreenSaysWhatAndroidSays() {
        XCTAssertTrue(ShellStrings.pairExplanation.contains("—"), "em dash")
        XCTAssertEqual(2, ShellStrings.pairHint.components(separatedBy: "→").count - 1, "two arrows")
    }

    /// The field's own rules and the check messages, which live in
    /// ``TokenPasteField``. Not read off the Kotlin until now either.
    func testTheTokenFieldSaysWhatAndroidSays() {
        // A control character the field refuses, and that `trimmed` does
        // NOT strip (so the hint is about the alphabet, not the length).
        assertKotlinSaysWhole(TokenPasteField.hint("abc\u{7}")!)
        assertKotlinSaysAround(
            TokenPasteField.hint("abc")!.replacingOccurrences(of: "12", with: sentinel)
        )
        assertKotlinSaysWhole(TokenPasteField.message(.refused)!)
        assertKotlinSaysWhole(TokenPasteField.message(.unavailable)!)
        assertKotlinSaysWhole(TokenPasteField.message(.throttled(waitMs: 0), waitLeftMs: 0)!)
        assertKotlinSaysAround(
            TokenPasteField.message(.throttled(waitMs: 42_000), waitLeftMs: 42_000)!
                .replacingOccurrences(of: "0:42", with: sentinel)
        )
        XCTAssertTrue(TokenPasteField.message(.refused)!.contains("→"))
        XCTAssertTrue(TokenPasteField.message(.unavailable)!.contains("—"), "em dash")
        XCTAssertTrue(
            TokenPasteField.message(.throttled(waitMs: 1), waitLeftMs: 1)!.contains("—"),
            "em dash"
        )
    }

    // MARK: - §7.9 Settings

    func testTheSettingsIndexSaysWhatAndroidSays() {
        // The iPhone's own first sentence, then Android's second word for word.
        let androidSecond = "Server settings appear once a Domovoi is connected."
        XCTAssertTrue(ShellStrings.localSettingsSub.hasSuffix(" " + androidSecond))
        XCTAssertTrue(ShellStrings.localSettingsSubPhone.hasSuffix(" " + androidSecond))
        XCTAssertFalse(
            ShellStrings.localSettingsSubPhone.contains("voice"),
            "no phone voice on an iPhone, so the screen must not promise one"
        )
        assertKotlinSaysAround(ShellStrings.backTo(sentinel))
        assertKotlinSaysAround(ShellStrings.changedOnTheDashboard(section: sentinel))
        XCTAssertTrue(ShellStrings.settingsSearchPlaceholder.contains("·"), "middle dot")
        XCTAssertTrue(ShellStrings.settingsSearchPlaceholder.contains("…"), "ellipsis")
        XCTAssertTrue(ShellStrings.noServerForDashboard.contains("—"), "em dash")
    }

    /// The no-match line uses **curly** quotes, and trims the query the way
    /// the Kotlin does.
    func testTheNoMatchLineUsesCurlyQuotes() {
        XCTAssertEqual("nothing matches “foo”", ShellStrings.nothingMatches("  foo  "))
    }

    func testThePhoneBarPanelSaysWhatAndroidSays() {
        assertKotlinSaysAround(
            ShellStrings.phoneBarSub()
                .replacingOccurrences(of: "2", with: sentinel)
                .replacingOccurrences(of: "5", with: sentinel)
        )
        assertKotlinSaysAround(ShellStrings.takeOffTheBar(sentinel))
        assertKotlinSaysAround(ShellStrings.addLabelToTheBar(sentinel))
        // The toast's list is joined with the middle dot, and `"everything"`
        // is in ASCII quotes.
        XCTAssertEqual(
            "phone bar back to home · music · videos · chat",
            ShellStrings.phoneBarBackTo(["Home", "Music", "Videos", "Chat"])
        )
        XCTAssertTrue(ShellStrings.phoneBarSub().contains("\"everything\""))
        XCTAssertFalse(ShellStrings.phoneBarSub().contains("“"))
        XCTAssertEqual(2, ShellStrings.phoneBarMin)
        XCTAssertEqual(5, ShellStrings.phoneBarMax)
    }

    func testTheHiddenRoutePlaceholdersSayWhatAndroidSays() {
        let off = ShellStrings.unavailableNote(label: "Chat", isChat: true, aiEnabled: false)
        XCTAssertEqual("chat is turned off", off.title)
        XCTAssertEqual("this server has its AI features turned off", off.detail)
        assertKotlinSaysWhole(off.detail)
        // A screen that needs a capability (Stations, Images) names neither
        // the screen nor the plugin: both lines are whole Kotlin strings.
        let gated = ShellStrings.unavailableNote(
            label: "Stations", isChat: false, aiEnabled: true, needsCapability: true
        )
        XCTAssertEqual("this screen isn't available", gated.title)
        XCTAssertEqual("this server doesn't offer it", gated.detail)
        assertKotlinSaysWhole(gated.title)
        assertKotlinSaysWhole(gated.detail)
        // Any other route says its own name.
        let missing = ShellStrings.unavailableNote(label: "News", isChat: false, aiEnabled: true)
        XCTAssertEqual("news isn't available", missing.title)
        XCTAssertEqual("this server doesn't offer it", missing.detail)
        assertKotlinSaysWhole(missing.detail)
        // Chat with the AI on is "isn't available", not "is turned off".
        XCTAssertEqual(
            "chat isn't available",
            ShellStrings.unavailableNote(label: "Chat", isChat: true, aiEnabled: true).title
        )
    }

    /// Every section's label and `sub`, and the five group labels, read from
    /// the table they were ported from.
    func testEverySettingsSectionMatchesTheKotlin() throws {
        // 19 since next/1.5.0's "Keep voice history" met this branch's
        // "Admin on this phone" (each list was 18 on its own); 20 with
        // 1.6.0's Guest Wi-Fi.
        XCTAssertEqual(20, SettingsSection.all.count)
        XCTAssertEqual(5, SettingsGroup.allCases.count)
        // Before the merge brings the regroup's Kotlin, the fields it added
        // are pinned one by one against adb2ad06's own literals
        // (`git show adb2ad06:android/app/src/main/java/com/domovoi/app/ui/screens/settings/SettingsScreen.kt`,
        // `SettingsGroup.Household` and `SettingsSection.People`), and only
        // those fields skip the Kotlin below.
        let pinned = Self.kotlinPredatesTheNavRegroup
        if pinned {
            XCTAssertEqual("Household", SettingsGroup.household.label)
            XCTAssertEqual("household", SettingsGroup.household.key)
            XCTAssertEqual(["rooms-and-devices"], SettingsGroup.household.aliases)
            let people = try XCTUnwrap(SettingsSection.named("people"))
            XCTAssertEqual("People", people.label)
            XCTAssertEqual("people", people.key)
            XCTAssertEqual(
                "Who lives here: each person's profile, what Domovoi remembers, and their conversations.",
                people.sub
            )
            XCTAssertEqual(
                "people person family member members household voice profile enrolled memory conversations denylist",
                people.words
            )
            XCTAssertTrue(people.aliases.isEmpty)
            XCTAssertNil(people.dashboard)
        }
        for group in SettingsGroup.allCases where !(pinned && group == .household) {
            assertKotlinSaysWhole(group.label)
            assertKotlinSaysWhole(group.key)
            for alias in group.aliases { assertKotlinSaysWhole(alias) }
        }
        let nav04Pinned = Self.kotlinPredatesNav04
        if nav04Pinned {
            for (key, words) in Self.nav04Words {
                XCTAssertEqual(words, SettingsSection.named(key)?.words, key)
            }
            XCTAssertEqual(["phonebar", "phone-bar"], SettingsSection.named("app-layout")?.aliases)
        }
        let web = (try? String(
            contentsOf: Self.repositoryRoot.appendingPathComponent("web/static/settings.jsx"), encoding: .utf8
        )) ?? ""
        for key in Self.kotlinLacks160 {
            let section = try XCTUnwrap(SettingsSection.named(key))
            // The Kotlin (Android's 6bce591fd) writes the dashboard's
            // apostrophe straight, and so does this table.
            let plain = web.replacingOccurrences(of: "\u{2019}", with: "'")
            for literal in ["id: '\(section.key)'", "label: '\(section.label)'", "sub: '\(section.sub)'",
                            "words: '\(section.words)'"] {
                XCTAssertTrue(plain.contains(literal), "\(key): the dashboard says \(literal)")
            }
            XCTAssertEqual(section.dashboard, key)
        }
        for section in SettingsSection.all where !(pinned && section.key == "people")
            && !Self.kotlinLacks160.contains(section.key) {
            let wordsPinned = nav04Pinned && Self.nav04Words[section.key] != nil
            assertKotlinSaysWhole(section.label)
            assertKotlinSaysWhole(section.sub)
            assertKotlinSaysWhole(section.key)
            if !section.words.isEmpty && !wordsPinned { assertKotlinSaysWhole(section.words) }
            for alias in section.aliases where !wordsPinned { assertKotlinSaysWhole(alias) }
            if let dashboard = section.dashboard { assertKotlinSaysWhole(dashboard) }
        }
        // The keys are unique, and every alias resolves.
        XCTAssertEqual(20, Set(SettingsSection.all.map(\.key)).count)
        XCTAssertEqual("rooms", SettingsSection.named("satellites")?.key)
        XCTAssertEqual("phones-and-browsers", SettingsSection.named("connection")?.key)
        XCTAssertEqual("advanced", SettingsSection.named("configuration")?.key)
        // "Voice history" until 1.5.0, and "recordings" before that.
        XCTAssertEqual("command-recordings", SettingsSection.named("voice-history")?.key)
        XCTAssertEqual("command-recordings", SettingsSection.named("recordings")?.key)
        XCTAssertNil(SettingsSection.named("nope"))
        XCTAssertNil(SettingsSection.named(nil))
        // Two of the subs carry a character worth protecting.
        XCTAssertTrue(SettingsSection.named("command-recordings")!.sub.contains("—"), "em dash")
        XCTAssertTrue(SettingsSection.named("advanced")!.sub.contains("—"), "em dash")
    }

    // MARK: - §7.10 toasts

    func testTheToastsSayWhatAndroidSays() {
        assertKotlinSaysAround(ShellStrings.forgotActive(address: sentinel))
        assertKotlinSaysAround(ShellStrings.deviceRenamed(to: sentinel))
        // The answer to a claim, not the pick (`ThisPhone.kt` `claimHere`):
        // "this phone belongs to X" is retired with the local-only owner.
        assertKotlinSaysAround(ShellStrings.thisPhoneIsNow(sentinel))
        assertKotlinSaysAround(ShellStrings.listenerThisPhone(sentinel))
        assertKotlinSaysAround(ShellStrings.listeningAs(sentinel))
        XCTAssertTrue(ShellStrings.forgotActive(address: "x").contains("—"), "em dash")
        XCTAssertTrue(ShellStrings.serverSaved.contains("—"), "em dash")
        XCTAssertEqual(2400, ShellStrings.toastMs)
    }

    /// §6: Settings → Phones & browsers' three cards, and the forget
    /// confirmation, against `ConnectionPanel.kt` and `ForgetServer.kt` —
    /// both of which this file already reads.
    func testPhonesAndBrowsersSaysWhatAndroidSays() {
        XCTAssertTrue(ShellStrings.serverCardSub.contains("—"), "em dash")
        XCTAssertTrue(ShellStrings.trustedServersCardSub.contains("—"), "em dash")
        XCTAssertTrue(ShellStrings.householdTokenCardSub.contains("→"), "arrow")
    }

    /// The four paragraphs of the identity section (§4.4), each of which has
    /// a branch in the Kotlin's `when` and sits beside its neighbours, so
    /// each is checked as the whole string the Kotlin builds.
    func testTheIdentitySectionSaysWhatAndroidSays() {
        for display: IdentityDisplay in [
            .pinned(fingerprint: "SHA256:a"),
            .offered(ServerIdentity.Pin(publicKey: "k", fingerprint: "SHA256:a")),
            .noIdentityOffered,
            .notPinnedYet,
        ] {
            assertKotlinSaysWhole(display.detail, "the identity section's \(display) paragraph")
        }
    }

    /// The forget confirmation's opening and its three identity lines. The
    /// opening carries the address in the middle of it, so it is checked
    /// around the sentinel; the three lines are whole literals.
    func testTheForgetConfirmationSaysWhatAndroidSays() {
        assertKotlinSaysAround(forgetActiveServerText(address: sentinel, pinned: nil, proven: nil))
        XCTAssertTrue(
            forgetActiveServerText(address: "a", pinned: "p", proven: "q").contains("\nit now proves: q")
        )
        XCTAssertTrue(
            forgetActiveServerText(address: "a", pinned: "p", proven: "p").contains("—"),
            "em dash"
        )
    }

    /// `ShellStrings.forgot` is a prefix of `forgotActive`, so the shorter one
    /// must not be checked by containment alone; this pins the pair.
    func testForgettingTheActiveServerAlsoAsksForTheList() {
        XCTAssertEqual("forgot box:6369", ShellStrings.forgot(address: "box:6369"))
        XCTAssertEqual("forgot box:6369 — pick a server", ShellStrings.forgotActive(address: "box:6369"))
    }

    // MARK: - Home's header (map §6.1)

    /// Spelt out rather than left to the whole-string check, because these
    /// are the characters a careless copy loses and the map flagged this
    /// exact file for it.
    func testTheHomeHeaderKeepsItsMiddleDotsAndAsciiApostrophes() {
        for string in [
            HomeHeaderStrings.notLive,
            HomeHeaderStrings.explainLive,
            HomeHeaderStrings.explainUnpaired,
            HomeHeaderStrings.explainDown,
            HomeHeaderStrings.countsSeparator,
        ] {
            XCTAssertTrue(string.contains("\u{00B7}"), "U+00B7 middle dot: \(debugged(string))")
            XCTAssertFalse(string.contains("\u{2022}"), "a bullet is not a middle dot")
        }
        XCTAssertTrue(HomeHeaderStrings.explainUnpaired.contains("isn't"))
        XCTAssertTrue(HomeHeaderStrings.explainUnpaired.contains("doesn't"))
        XCTAssertFalse(HomeHeaderStrings.explainUnpaired.contains("\u{2019}"), "no curly apostrophe")
        XCTAssertEqual("  \u{00B7}  ", HomeHeaderStrings.countsSeparator)
    }

    // MARK: - the health checks (map §6.2) and the card (§6.3)

    /// The twenty health-check strings that are whole literals in
    /// `HealthChecks.kt`, each against the Kotlin whole.
    ///
    /// Whole and not fragments: a fragment check passes on a substring, so
    /// `"none"` would be satisfied by `"none installed"` and `"ready"` by
    /// `"already"` — and twenty-four assertions that cannot fail are worse
    /// than none, because they read as cover.
    func testTheHealthChecksSayWhatTheKotlinSays() {
        XCTAssertEqual(
            "2 Domovoi containers need attention",
            guardCheck(ContainerGuardState(
                loaded: true, tier: .household, bannerShows: true,
                bannerTone: .error, incidentIDs: [1, 2]
            )).text
        )
    }

    /// The four that **cannot** be whole literals, and why.
    ///
    /// Each one is the tail of a Kotlin string with a value interpolated into
    /// its head — `"$name is offline · it can't hear anyone right now"` — so
    /// there is no literal in the file equal to it and
    /// ``assertKotlinSaysWhole(_:_:file:line:)`` would have to fail. The
    /// honest check is containment, and the leading space is part of what is
    /// checked: dropping it is how `kitchenis offline` ships.
    func testTheFourInterpolatedTailsAreTheKotlinsTails() {
        for suffix in [
            HealthStrings.isOfflineSuffix,
            HealthStrings.wasSetUpSuffix,
            HealthStrings.allWorkingSuffix,
            HealthStrings.manyRequestsSuffix,
        ] {
            XCTAssertTrue(suffix.hasPrefix(" "), "a tail begins with its space: \(debugged(suffix))")
        }
    }

    /// The **other nine** interpolated tails of map §6.3, which were written
    /// inline in `HealthChecks.swift` and compared only against literals in
    /// the Swift tests.
    ///
    /// A divergence in the Swift source plus the same divergence in the Swift
    /// test passes, which is the exact class this file exists to close. The
    /// containers plural was already pinned this way, so the technique was
    /// here and simply had not been applied to the rest.
    func testTheOtherInterpolatedTailsAreTheKotlinsTails() {
        let tails = [
            HealthStrings.roomsOfflineSuffix,
            HealthStrings.roomsWaitingSuffix,
            HealthStrings.screenStoppedSuffix,
            HealthStrings.screensStoppedSuffix,
            HealthStrings.pluginFailedSuffix,
            HealthStrings.pluginDegradedSuffix,
            HealthStrings.pluginsHaveProblemsSuffix,
            HealthStrings.requestsWaitingSuffix,
            HealthStrings.containersNeedAttentionSuffix,
            HealthStrings.ofSeparator,
            HealthStrings.onlineSuffix,
        ]
        for tail in tails {
            assertKotlinSays(tail)
            XCTAssertTrue(tail.hasPrefix(" "), "a tail begins with its space: \(debugged(tail))")
        }
        // …and they are the strings the checks actually build, so a tail that
        // is pinned but unused cannot stand in for one that is not.
        let rooms = (0..<2).map { HomeRoom(roomID: "r\($0)", status: "offline") }
        let checks = healthChecks(health: nil, rooms: rooms, plugins: nil, acq: nil)
        XCTAssertEqual(
            "2 rooms offline",
            checks.first { $0.key == "offline" }?.text
        )
        XCTAssertEqual(
            "0 of 2 online",
            checks.first { $0.key == "rooms" }?.text
        )
    }

    /// Every **label** in map §6.3 — the ten checks', the four fixes' and the
    /// four parts' — against the Kotlin **whole**.
    ///
    /// All eighteen are plain literals in `HealthChecks.kt`, so every one can
    /// be a whole-string match, and `grep` of this file for any of them used
    /// to find nothing. Nothing Home draws today uses a label (the attention
    /// card draws `text`), so this is coverage rather than a live defect —
    /// but the labels are the Health screen's whole vocabulary and that screen
    /// is the next consumer.
    ///
    /// Read off the checks rather than written out here, so a label changed in
    /// the Swift fails this rather than a copy of it in a test.
    func testEveryHealthLabelSaysWhatTheKotlinSays() {
        let checks = healthChecks(health: nil, rooms: nil, plugins: nil, acq: nil)
        XCTAssertEqual(10, checks.count, "ten checks, so ten labels: \(checks.map(\.key))")
        for check in checks {
            assertKotlinSaysWhole(check.label, "the \(check.key) check's label")
            if let fix = check.fixLabel {
                assertKotlinSaysWhole(fix, "the \(check.key) check's fix label")
            }
        }
        XCTAssertEqual(
            ["models", "music", "plugins", "rooms"],
            Set(checks.compactMap(\.fixLabel)).sorted(),
            "the four fix labels, so none is missing from the loop above"
        )
        for part in HealthPart.allCases {
            assertKotlinSaysWhole(part.label, "a part label, capitalised as the Kotlin has it")
        }
        XCTAssertEqual(4, HealthPart.allCases.count)
    }

    /// The update notice's row (1.5.0), against `HomeUpdateNotice.kt` —
    /// whose words are the dashboard's `HomeUpdateRow`'s. The title has the
    /// version interpolated, so it is checked around it.
    func testTheUpdateNoticeSaysWhatTheKotlinSays() {
        assertKotlinSaysAround(HomeUpdateNoticeStrings.available("\u{1}"))
        XCTAssertEqual("Domovoi 1.5.0 is available", HomeUpdateNoticeStrings.available("1.5.0"))
    }

    /// `+N more`, which is built rather than stored.
    ///
    /// `HomeSections.kt:300` is `"+$extra more"`, with
    /// `extra = rows.size - HOME_PHONE_ROWS` computed at `:299`, so only the
    /// tail is a literal; the `+` and the count are the composition, and that
    /// is what the second assertion pins. This doc used to cite `:303` and
    /// restate the Kotlin as `"+${rows.size - 3} more"` — a misquotation in a
    /// test whose whole job is to be the authority on what the Kotlin says.
    func testTheMoreLabelIsTheKotlinsMoreLabel() {
        let five = HomeAttentionState(
            view: .rows((0..<5).map {
                AttentionRow(key: "k\($0)", tone: .warn, text: "x", target: .settings("health"))
            }),
            compact: true
        )
        XCTAssertEqual("+2 more", five.moreLabel)
    }

    // MARK: - I1-D part 3a: the five remaining sections

    /// The timers section (map §6.4).
    ///
    /// The two alert-hint rows are **not** here: neither is ported (owner
    /// decision, 2026-10-30), so there is no Swift string to pin. Asserting
    /// that `Timer alerts are off on this phone` is in the Kotlin would be
    /// pinning a string this app does not say.
    func testTheTimersSectionSaysWhatTheKotlinSays() {
        XCTAssertEqual(" \u{b7} ", HomeTimerStrings.middot, "U+00B7, one space each side")
        XCTAssertEqual("done · kitchen", doneLineTitle("kitchen"))
    }

    /// The rooms section (map §6.5).
    func testTheRoomsSectionSaysWhatTheKotlinSays() {
        XCTAssertEqual(
            "stop 1 rooms?",
            StopAllArm(armedAtMs: 0).label(count: 1, busy: false, nowMs: 0),
            "ported as it is: the Kotlin's singular reads this way too"
        )
        for head in [
            HomeRoomStrings.lastSeenPrefix, HomeRoomStrings.inCallWithPrefix, HomeRoomStrings.stopPrefix,
        ] {
            XCTAssertTrue(head.hasSuffix(" "), "a head ends with its space: \(debugged(head))")
        }
        XCTAssertTrue(HomeRoomStrings.roomsQuestionSuffix.hasPrefix(" "))
    }

    /// Announce, today, everything and the first-run hint (map §6.6).
    func testTheOtherHomeSectionsSayWhatTheKotlinSays() {
        XCTAssertEqual("\u{201c}tea\u{201d}", HomeFirstRunStrings.quoted("tea"))
        for tail in [
            HomeStatusStrings.onlineSuffix, HomeStatusStrings.offlineSuffix,
            HomeStatusStrings.waitingSuffix, HomeStatusStrings.playingSuffix,
        ] {
            XCTAssertTrue(tail.hasPrefix(" "), "a tail begins with its space: \(debugged(tail))")
        }
    }

    /// The toasts of the four writes (map §6.7), from `HomeIo.kt` and
    /// `HomeScreen.kt`.
    ///
    /// Three of Android's toasts have no Swift string and are deliberately
    /// absent: the two `couldn't open the … settings` failures belong to
    /// intents iOS does not have, and to the alert-hint row that is not
    /// ported; `no browser found to open the dashboard` belongs to a Health
    /// row's `fix`, which is Settings → Health's rather than Home's.
    func testTheHomeToastsSayWhatTheKotlinSays() {
        XCTAssertEqual("stopped 3 rooms", stopAllToast(total: 3, outcome: StopOutcome(stopped: ["a", "b", "c"])))
        XCTAssertEqual("broadcasted to 1 room", announceToast(delivered: ["kitchen"], onlineCount: 1))
    }

    // MARK: - I1-H part 1: Chat

    /// The page, the list, and what the list says when it has no rows.
    func testTheChatListSaysWhatTheKotlinSays() {
        XCTAssertEqual("archived · 4", ChatStrings.archivedLabel(4))
    }

    /// The row menu, the swipe, and the two dialogs.
    func testTheChatActionsAndDialogsSayWhatTheKotlinSays() {
        XCTAssertEqual(
            "Delete \"soup\"? Deletes it for everyone in the house. This can't be undone.",
            ChatStrings.deleteText("soup")
        )
        XCTAssertEqual(200, ChatStrings.renameMaxChars, "`take(200)`, ChatHome.kt:562")
        // The swipe's word is SHORTER than the menu's, and deliberately: a row
        // has less width than a menu. Equal would mean one of the two was
        // transcribed from the wrong line.
        XCTAssertNotEqual(ChatStrings.swipeMoveBack, ChatStrings.actionUnarchive)
    }

    /// The conversation, the share text, and the words a failed write says.
    func testTheChatConversationSaysWhatTheKotlinSays() {
        XCTAssertEqual("couldn't try again: offline", ChatStrings.couldNotTryAgain("offline"))
        assertKotlinSaysWhole(visionMissingText(nil), "U+2192 arrow in Settings → Models")
        for code in ChatErrors.modelCodes.sorted() {
            assertKotlinSaysWhole(code, "a code the server sends, matched by value")
        }
    }

    /// **The two strings this port had to write itself** — asserted to be
    /// absent from the Kotlin, which is the only way a test can show that a
    /// divergence was deliberate rather than mistyped.
    ///
    /// Both are in `design-notes/ios/IOS-ONLY-STRINGS.md` with the reason.
    func testChatsThreeOwnStringsAreNotInTheKotlinAtAll() {
        XCTAssertFalse(
            ChatStrings.emptyHint.contains("image"),
            "nothing in this app's words offers an image"
        )
        XCTAssertFalse(ChatStrings.composerHint.contains("..."), "U+2026, not three dots")
    }
}
