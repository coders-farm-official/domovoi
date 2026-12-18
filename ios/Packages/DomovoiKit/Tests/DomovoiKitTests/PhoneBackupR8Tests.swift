import Foundation
import XCTest
@testable import DomovoiKit

// Security round 8, the iPhone's phone backup (R8-IOS-BACKUP-A-4, A-5, A-1).
// The engine against FakeHouse (PhoneBackupEngineTests.swift).

final class PhoneBackupR8Tests: XCTestCase {

    let ledger = PhoneBackupMemoryLedger()

    func engine(_ house: FakeHouse) -> PhoneBackupEngine {
        let ledger = self.ledger
        return PhoneBackupEngine(
            house: house, ledgerFor: { _ in ledger },
            hooks: .init(sleep: { _ in }, report: { _ in })
        )
    }

    // MARK: - A-4: only to a house that proved its pinned key

    func testAHouseThatHasNotProvedItsKeyGetsNothingAndTheRunSaysWhy() async throws {
        let house = FakeHouse()
        await house.configure { $0.unproved = PhoneBackupStrings.notProved }
        let src = try FakeSource()
        try src.add("a", path: "IMG_1.JPG", bytes: Data("one".utf8))
        let outcome = await engine(house).run(sources: [src])
        guard case .notAllowed(let code, let detail) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(code, "house_not_proved")
        XCTAssertEqual(detail, PhoneBackupStrings.notProved)
        let log = await house.log
        XCTAssertTrue(log.isEmpty, "not even a status was asked: \(log)")
        XCTAssertEqual(src.exports, 0, "nothing was read")
    }

    func testOnlyAVerifiedHouseIsProvedAndTheOthersEachHaveTheirOwnLine() {
        XCTAssertNil(PhoneBackupRules.unprovedLine(.verified(fingerprint: "ab", pinnedNow: false)))
        XCTAssertEqual(PhoneBackupRules.unprovedLine(.legacy(offered: nil)), PhoneBackupStrings.notPinned,
                       "an unpinned (unverified) house is not proved")
        XCTAssertEqual(PhoneBackupRules.unprovedLine(.mismatch(expected: "a", seen: "b", seenPin: nil)),
                       PhoneBackupStrings.notTheSameHouse)
        XCTAssertEqual(PhoneBackupRules.unprovedLine(.unproven(expected: "a", reason: "x")), PhoneBackupStrings.notProved)
        XCTAssertEqual(PhoneBackupRules.unprovedLine(.unavailable(expected: nil, reason: "x")), PhoneBackupStrings.houseNotUp)
        XCTAssertEqual(PhoneBackupRules.unprovedLine(nil), PhoneBackupStrings.notProved)
    }

    // MARK: - A-5: offsets and lengths from the house

    func testANegativeReceivedAtBeginFailsThatFileWithALineAndTheRestGoes() async throws {
        let house = FakeHouse()
        await house.configure { $0.begunReceived["bad.JPG"] = -5 }
        let src = try FakeSource()
        try src.add("a", path: "bad.JPG", bytes: Data("one one one".utf8))
        try src.add("b", path: "good.JPG", bytes: Data("two two".utf8))
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.skipped.map(\.path), ["bad.JPG"])
        XCTAssertEqual(s.skipped.first?.code, "bad_offset")
        XCTAssertEqual(s.skipped.first?.detail, PhoneBackupStrings.badOffset)
        XCTAssertEqual(s.uploaded, 1)
        let stored = await house.stored
        XCTAssertNil(stored["bad.JPG"])
        XCTAssertNotNil(stored["good.JPG"])
    }

    func testAReceivedPastTheFileEndAtBeginAndInAChunkAnswerAreRefusedToo() async throws {
        let house = FakeHouse()
        await house.configure { $0.begunReceived["big.JPG"] = 1_000_000 }
        let src = try FakeSource()
        try src.add("a", path: "big.JPG", bytes: Data("tiny".utf8))
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.skipped.first?.code, "bad_offset")

        let house2 = FakeHouse()
        await house2.configure { $0.putSays = -1 }
        let src2 = try FakeSource()
        try src2.add("a", path: "x.JPG", bytes: Data("some bytes".utf8))
        let again = PhoneBackupEngine(house: house2, ledgerFor: { _ in PhoneBackupMemoryLedger() },
                                      hooks: .init(sleep: { _ in }, report: { _ in }))
        let outcome2 = await again.run(sources: [src2])
        guard case .finished(let s2) = outcome2 else { return XCTFail("\(outcome2)") }
        XCTAssertEqual(s2.skipped.first?.code, "bad_offset")
    }

    func testARefusalThatNamesANegativeReceivedIsRefusedTooNotFollowed() async throws {
        let house = FakeHouse()
        await house.configure {
            $0.refusePuts = [PhoneBackupRefusal(status: 409, code: "wrong_offset", received: -9)]
        }
        let src = try FakeSource()
        try src.add("a", path: "x.JPG", bytes: Data("some bytes".utf8))
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.skipped.first?.code, "bad_offset")
    }

    // MARK: - IOS-FIXES-4: answers that never move the offset forward

    private func stallRun(_ house: FakeHouse, size: Int) async throws -> (PhoneBackupSummary?, PhoneBackupOutcome) {
        await house.configure { h in
            h.statusAnswer = PhoneBackupStatus(person: .init(id: 3, name: "Sam"), housePath: "P", limitBytes: 1 << 30,
                                               usedBytes: 0, rules: PhoneBackupHouseRules(chunkMaxBytes: 4))
        }
        let src = try FakeSource()
        try src.add("a", path: "x.JPG", bytes: Data(repeating: 0x41, count: size))
        let outcome = await engine(house).run(sources: [src])
        if case .finished(let s) = outcome { return (s, outcome) }
        return (nil, outcome)
    }

    func testAHouseThatAlwaysAnswersTheSameOffsetStopsTheFileAfterTheLimit() async throws {
        let house = FakeHouse()
        await house.configure { $0.putQueue = Array(repeating: 0, count: 100) }
        let (s, outcome) = try await stallRun(house, size: 10)
        guard let s else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.skipped.first?.code, "bad_offset")
        let puts = await house.puts.count
        XCTAssertEqual(puts, PhoneBackupEngine.irregularLimit)
    }

    func testAHouseThatKeepsGoingBackwardStopsTheFileToo() async throws {
        let house = FakeHouse()
        await house.configure { h in
            h.startAt["x.JPG"] = 8
            h.putQueue = [6, 4, 2, 0, 0, 0, 0, 0]
        }
        let (s, outcome) = try await stallRun(house, size: 10)
        guard let s else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.skipped.first?.code, "bad_offset")
        let puts = await house.puts.count
        XCTAssertEqual(puts, PhoneBackupEngine.irregularLimit)
    }

    func testAHouseThatAlternatesEarlierAndOneByteTooFarStopsTheFile() async throws {
        let house = FakeHouse()
        // chunk 4: an earlier offset, then sent + 4 + 1, again and again.
        await house.configure { $0.putQueue = [0, 5, 0, 5, 0, 5, 0, 5, 0, 5, 0, 5, 0, 5, 0, 5, 0, 5, 0, 5] }
        let (s, outcome) = try await stallRun(house, size: 10)
        guard let s else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.skipped.first?.code, "bad_offset")
        let puts = await house.puts.count
        XCTAssertLessThanOrEqual(puts, PhoneBackupEngine.irregularLimit)
    }

    func testAHouseThatCreepsForwardOneBytePerChunkStopsTheFile() async throws {
        let house = FakeHouse()
        await house.configure { $0.putQueue = Array(1...40).map { Int64($0) } }
        let (s, outcome) = try await stallRun(house, size: 40)
        guard let s else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.skipped.first?.code, "bad_offset")
        let puts = await house.puts.count
        XCTAssertEqual(puts, PhoneBackupEngine.irregularLimit)
    }

    func testAFinishThatKeepsSayingNotCompleteResumeEarlierStopsTheFile() async throws {
        let house = FakeHouse()
        // The chunks are all answered honestly, but the finish always
        // sends the phone back to 0 (the house "loses" the bytes).
        await house.configure { $0.finishAlwaysSays = PhoneBackupRefusal(status: 409, code: "not_complete", received: 0) }
        let (s, outcome) = try await stallRun(house, size: 10)
        guard let s else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.skipped.first?.code, "bad_offset")
        let puts = await house.puts.count
        XCTAssertLessThan(puts, 60, "the cap was not what stopped it")
    }

    func testOneRealResumeFollowedByHonestAnswersFinishesTheFile() async throws {
        let house = FakeHouse()
        // 10 bytes in chunks of 4: the first put says 0 (a real resume),
        // then every answer is honest.
        await house.configure { $0.putQueue = [0] }
        let (s, outcome) = try await stallRun(house, size: 10)
        guard let s else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.uploaded, 1)
        XCTAssertTrue(s.skipped.isEmpty)
    }

    func testAHouseThatAdvancesNormallyFinishesTheFile() async throws {
        let house = FakeHouse()
        let (s, outcome) = try await stallRun(house, size: 10)
        guard let s else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.uploaded, 1)
        XCTAssertTrue(s.skipped.isEmpty)
    }

    func testAHouseThatStallsOnceThenAdvancesFinishesTheFile() async throws {
        let house = FakeHouse()
        await house.configure { $0.putQueue = [0] }
        let (s, outcome) = try await stallRun(house, size: 10)
        guard let s else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.uploaded, 1)
        XCTAssertTrue(s.skipped.isEmpty)
    }

    // MARK: - A-1: confirmed files are not asked about again

    func testWhatTheHouseConfirmedIsNotAskedAboutAgainEvenWhenTheEntryIsLost() async throws {
        let house = FakeHouse()
        let src = try FakeSource(key: "ios-folder:x", photos: false)
        for i in 0..<5 { try src.add("f\(i)", path: "f\(i).txt", bytes: Data("file \(i)".utf8)) }
        _ = await engine(house).run(sources: [src])
        let first = await house.checks.flatMap { $0 }.count
        XCTAssertEqual(first, 5)

        // The phone forgets which originals were sent (their entries read as
        // pending again): the house's own confirmations are what remain.
        var saved = PhoneBackupLedger.decoded(ledger.load())
        for id in saved.folders["ios-folder:x"]?.keys.map({ $0 }) ?? [] {
            saved.update("ios-folder:x", id) { $0.state = "pending" }
        }
        ledger.save(saved.encoded())
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        let second = await house.checks.flatMap { $0 }.count
        XCTAssertEqual(second, first, "no file was asked about twice")
        XCTAssertEqual(s.alreadyThere, 5)
        XCTAssertEqual(s.uploaded, 0)
    }
}
