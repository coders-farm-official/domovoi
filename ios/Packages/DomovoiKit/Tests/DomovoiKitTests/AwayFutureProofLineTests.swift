import CryptoKit
import Foundation
import XCTest
@testable import DomovoiKit

/// The away chat card's DAC2 line: exactly one of three strings, or none.
/// The word "quantum" is never shown, and "future-proof" is never said for
/// a connection that didn't use DAC2.
@MainActor
final class AwayFutureProofLineTests: XCTestCase {

    private let chat = "Chat from away is future-proof."
    private let needsUpdate = "Your house needs a Domovoi update for future-proof chat from away. Chat still works and is still encrypted."
    private let lost = "Your house used to have future-proof protection and now doesn't. Connect on your home Wi-Fi to check it."

    func testTheThreeStringsAreExact() {
        XCTAssertEqual(AwayStrings.futureProofChat, chat)
        XCTAssertEqual(AwayStrings.futureProofNeedsUpdate, needsUpdate)
        XCTAssertEqual(AwayStrings.futureProofLost, lost)
        XCTAssertEqual(AwayStrings.line(for: .dac2Unanswered), AwayStrings.unreachable, "a close before message 2 is can't reach, not the lost line")
    }

    func testEachStatePicksItsLineExactly() {
        func line(_ p: Bool, _ d: Bool?, _ b: Bool = false) -> String? {
            AwayStrings.futureProofLine(pinned: p, lastConnectionDAC2: d, broken: b)
        }
        XCTAssertEqual(line(true, true), chat)
        XCTAssertEqual(line(false, false), needsUpdate)
        // Broken wins, whatever else is known.
        for pinned in [true, false] {
            for d in [true, false, nil] as [Bool?] { XCTAssertEqual(line(pinned, d, true), lost) }
        }
        // Nothing known yet: no line.
        XCTAssertNil(line(false, nil))
        XCTAssertNil(line(true, nil))
    }

    func testNoFutureProofLineForADAC1Connection() {
        for pinned in [true, false] {
            let l = AwayStrings.futureProofLine(pinned: pinned, lastConnectionDAC2: false, broken: false)
            XCTAssertFalse(l?.lowercased().contains("future-proof chat from away is") ?? false)
            XCTAssertNotEqual(l, chat)
        }
        // And a DAC2 connection that isn't pinned says nothing.
        XCTAssertNil(AwayStrings.futureProofLine(pinned: false, lastConnectionDAC2: true, broken: false))
    }

    func testTheModelSaysNothingBeforeAnyConnection() {
        let keys = AwayKeyStore()
        let (m, _) = awayModel(FakeAwayHouse(), keys: keys)
        XCTAssertNil(m.futureProofLine, "no keys")
        let e = AwayEnrolment(server: ServerCredentials.normalize("http://192.168.1.20:6369"), torAuthPrivate: NoiseKeyPair.generate().privateKey,
                              noisePrivate: NoiseKeyPair.generate().privateKey,
                              onion: String(repeating: "a", count: 56) + ".onion", port: 80,
                              houseNoisePublic: NoiseKeyPair.generate().publicKey, proto: 1)
        XCTAssertTrue(keys.keep(e))
        keys.pinHandshake(server: e.server)
        XCTAssertNil(m.futureProofLine, "pinned, but away chat never connected")
    }

    // MARK: what is recorded, per server

    private func enrolled(_ keys: AwayKeyStore, server: String = "http://192.168.1.20:6369") -> AwayEnrolment {
        let e = AwayEnrolment(server: ServerCredentials.normalize(server), torAuthPrivate: NoiseKeyPair.generate().privateKey,
                              noisePrivate: NoiseKeyPair.generate().privateKey,
                              onion: String(repeating: "a", count: 56) + ".onion", port: 80,
                              houseNoisePublic: NoiseKeyPair.generate().publicKey, proto: 1)
        XCTAssertTrue(keys.keep(e))
        return e
    }

    func testTheCardFollowsWhatTheKeyStoreRecorded() {
        let keys = AwayKeyStore()
        let (m, _) = awayModel(FakeAwayHouse(), keys: keys)
        let e = enrolled(keys)
        XCTAssertNil(m.futureProofLine, "fresh: nothing known")
        // DAC1 on an unpinned house.
        keys.recordConnection(server: e.server, dac2: false)
        XCTAssertEqual(m.futureProofLine, needsUpdate)
        // DAC2 completes: pinned, DAC2.
        keys.pinHandshake(server: e.server)
        keys.recordConnection(server: e.server, dac2: true)
        XCTAssertEqual(m.futureProofLine, chat)
        // A pinned house closing before message 2.
        keys.markPinBroken(server: e.server)
        XCTAssertEqual(m.futureProofLine, lost)
        // A passing home check with a verified v2 document: nothing.
        keys.clearPinBroken(server: e.server)
        XCTAssertNil(m.futureProofLine)
        // The next real DAC2 connection.
        keys.recordConnection(server: e.server, dac2: true)
        XCTAssertEqual(m.futureProofLine, chat)
    }

    func testADAC2ConnectionClearsABrokenPinAndClearingNeedsABrokenPin() {
        let keys = AwayKeyStore()
        let e = enrolled(keys)
        keys.pinHandshake(server: e.server)
        keys.recordConnection(server: e.server, dac2: true)
        keys.clearPinBroken(server: e.server)   // not broken: no change
        XCTAssertEqual(keys.pqLink(for: e.server).lastDAC2, true)
        keys.markPinBroken(server: e.server)
        keys.recordConnection(server: e.server, dac2: true)
        XCTAssertFalse(keys.pqLink(for: e.server).broken)
    }

    func testTheRecordGoesWithTheEnrolment() {
        let keys = AwayKeyStore()
        let e = enrolled(keys)
        keys.recordConnection(server: e.server, dac2: false)
        keys.markPinBroken(server: e.server)
        XCTAssertTrue(keys.pqLink(for: e.server).broken)
        _ = enrolled(keys)   // a fresh enrolment
        let fresh = keys.pqLink(for: e.server)
        XCTAssertNil(fresh.lastDAC2)
        XCTAssertFalse(fresh.broken)
        keys.recordConnection(server: e.server, dac2: false)
        _ = keys.wipe(server: e.server)
        XCTAssertNil(keys.pqLink(for: e.server).lastDAC2)
        // Nothing recorded for a server with no keys.
        keys.recordConnection(server: "http://10.0.0.9:6369", dac2: true)
        XCTAssertNil(keys.pqLink(for: "http://10.0.0.9:6369").lastDAC2)
    }

    // MARK: no "quantum" anywhere the person can read

    private func iosRoot() -> URL {
        // .../ios/Packages/DomovoiKit/Tests/DomovoiKitTests/<this file>
        URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
    }

    private func sources(_ roots: [String]) throws -> [(String, String)] {
        var out: [(String, String)] = []
        for r in roots {
            let dir = iosRoot().appendingPathComponent(r)
            guard let e = FileManager.default.enumerator(at: dir, includingPropertiesForKeys: nil) else { continue }
            for case let url as URL in e where url.pathExtension == "swift" {
                if let text = try? String(contentsOf: url, encoding: .utf8) { out.append((url.path, text)) }
            }
        }
        return out
    }

    func testNoSourceFileMentionsQuantum() throws {
        let files = try sources(["Packages/DomovoiKit/Sources", "Domovoi"])
        try XCTSkipIf(files.isEmpty, "sources not visible from this test run")
        for (path, text) in files {
            XCTAssertFalse(text.lowercased().contains("quantum"), path)
        }
    }

    func testTheChatHeaderLabelIsGone() throws {
        let files = try sources(["Domovoi/Chat"]).filter { $0.0.hasSuffix("AwayChatView.swift") }
        try XCTSkipIf(files.isEmpty, "sources not visible from this test run")
        let text = files[0].1
        XCTAssertFalse(text.contains("hybridLink"))
        XCTAssertFalse(text.contains("futureProof"))
        XCTAssertFalse(text.lowercased().contains("future-proof"))
    }
}
