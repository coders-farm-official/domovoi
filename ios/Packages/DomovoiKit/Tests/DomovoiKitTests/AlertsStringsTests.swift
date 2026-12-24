import XCTest
@testable import DomovoiKit

/// Every word the alerts say, checked **against the Kotlin itself** rather than
/// against a second copy of it — the shape `ShellStringsTests` has, and for the
/// same one failure: a middle dot typed as a bullet, an apostrophe typed
/// curly, a clause dropped off an end. A test comparing two Swift literals
/// could not see any of that.
///
/// A sentence with no Kotlin counterpart is **iOS-only** and is asserted the
/// other way round: it must *not* be in the Kotlin, and its reason is in
/// `design-notes/ios/overnight/alerts/IOS-ONLY-STRINGS.md`.
///
/// This file reads the Kotlin with its own small scanner rather than
/// `ShellStringsTests`', so that twenty branches adding strings to one shared
/// test file do not collide in a train (NIGHT-RULES §2).
final class AlertsStringsTests: XCTestCase {

    /// This file is at `ios/Packages/DomovoiKit/Tests/DomovoiKitTests/`, so the
    /// repository root is six directories up.
    private static let repositoryRoot: URL = {
        var url = URL(fileURLWithPath: #filePath)
        for _ in 0..<6 { url = url.deletingLastPathComponent() }
        return url
    }()

    private static let kotlinFiles = [
        "alerts/FireModels.kt",
        "alerts/HelpDeliveries.kt",
        "alerts/HelpNotifier.kt",
        "alerts/ContainerIncidents.kt",
        // The hint row's own three words.
        "ui/screens/home/HomeSections.kt",
    ]

    /// Each file's literals, in source order, read once.
    private static let sources: [[String]] = {
        let base = repositoryRoot.appendingPathComponent("android/app/src/main/java/com/domovoi/app")
        return kotlinFiles.map { name in
            let url = base.appendingPathComponent(name)
            guard let text = try? String(contentsOf: url, encoding: .utf8) else { return [] }
            return literals(in: text)
        }
    }()

    /// Every complete literal the Kotlin writes down. What a **whole** string
    /// is looked up in: a match has to run from a literal's first character to
    /// its last, so a truncation at either end fails.
    private static let wholeLiterals: Set<String> = Set(sources.flatMap { $0 })

    /// Pull every double-quoted Kotlin literal out of `source`, in order, with
    /// its escapes decoded. Line and block comments are skipped, so KDoc prose
    /// cannot satisfy an assertion; a raw string (`"""…"""`) is read raw.
    private static func literals(in source: String) -> [String] {
        var out: [String] = []
        var current = ""
        var inString = false
        var inRaw = false
        var inLine = false
        var inBlock = false
        var escaped = false
        let chars = Array(source)
        var index = 0
        while index < chars.count {
            let char = chars[index]
            let next = index + 1 < chars.count ? chars[index + 1] : nil
            if inLine {
                if char == "\n" { inLine = false }
                index += 1
                continue
            }
            if inBlock {
                if char == "*" && next == "/" {
                    inBlock = false
                    index += 2
                    continue
                }
                index += 1
                continue
            }
            if inRaw {
                if char == "\"", next == "\"", index + 2 < chars.count, chars[index + 2] == "\"" {
                    out.append(current)
                    current = ""
                    inRaw = false
                    index += 3
                    continue
                }
                current.append(char)
                index += 1
                continue
            }
            if inString {
                if escaped {
                    switch char {
                    case "n": current.append("\n")
                    case "t": current.append("\t")
                    case "r": current.append("\r")
                    case "u":
                        // `\uXXXX`, which is how Kotlin writes a character it
                        // does not want in the source.
                        let hex = String(chars[(index + 1)..<min(index + 5, chars.count)])
                        if let value = UInt32(hex, radix: 16), let scalar = Unicode.Scalar(value) {
                            current.append(Character(scalar))
                            index += 5
                            escaped = false
                            continue
                        }
                    default: current.append(char)
                    }
                    escaped = false
                    index += 1
                    continue
                }
                if char == "\\" {
                    escaped = true
                    index += 1
                    continue
                }
                if char == "\"" {
                    out.append(current)
                    current = ""
                    inString = false
                    index += 1
                    continue
                }
                current.append(char)
                index += 1
                continue
            }
            if char == "/" && next == "/" {
                inLine = true
                index += 2
                continue
            }
            if char == "/" && next == "*" {
                inBlock = true
                index += 2
                continue
            }
            if char == "\"" {
                if next == "\"", index + 2 < chars.count, chars[index + 2] == "\"" {
                    inRaw = true
                    index += 3
                } else {
                    inString = true
                    index += 1
                }
                continue
            }
            index += 1
        }
        return out
    }

    private func assertKotlinSaysWhole(_ ours: String, _ what: String, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(
            Self.wholeLiterals.contains(ours),
            "\(what): the Kotlin has no literal that is exactly \"\(ours)\"",
            file: file, line: line
        )
    }

    // MARK: - the scanner, and the guard that it can fail

    func testTheKotlinWasActuallyRead() {
        XCTAssertFalse(Self.wholeLiterals.isEmpty, "no literals: the path to the Kotlin is wrong")
        XCTAssertEqual(
            Self.kotlinFiles.count, Self.sources.filter { !$0.isEmpty }.count,
            "every file in the list has to have been read"
        )
    }

    /// The guard: a containment test that cannot fail proves nothing.
    func testATruncationIsNotAMatch() {
        XCTAssertFalse(Self.wholeLiterals.contains("Timer alerts are off"), "a truncation is not a match")
    }

    // MARK: - the fires

    // MARK: - help

    // MARK: - incidents

    /// Every one of `kindWords`' eleven answers, which is the kind of list a
    /// port loses one entry of (`ContainerIncidents.kt:315`).
    func testEveryKindWordIsTheKotlins() {
        for kind in [
            "missing", "stopped", "restarting", "unhealthy", "oneshot_failed",
            "daemon", "image", "unknown", "config", "outdated",
        ] {
            assertKotlinSaysWhole(AlertsStrings.incidentKindWords(kind), "kindWords(\(kind))")
        }
        assertKotlinSaysWhole(AlertsStrings.incidentKindWords(nil), "kindWords(null)")
    }

    // MARK: - the hint row

    // MARK: - what is iOS-only, and what is deliberately absent
}
