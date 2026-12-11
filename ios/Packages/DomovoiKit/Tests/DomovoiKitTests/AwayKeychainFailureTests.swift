import Foundation
import XCTest
@testable import DomovoiKit

private let home = "http://192.168.1.20:6369"

/// A Keychain whose pin item can't be read (a locked phone:
/// `errSecInteractionNotAllowed`) while `failPinReads` is set. Writes still
/// work, and are logged, so a test can see what was written from a failed read.
final class PinFaultKeychain: KeychainItems, @unchecked Sendable {
    let inner = InMemoryKeychain()
    private let lock = NSLock()
    private var _failPinReads = false
    private var _writes: [String] = []

    var failPinReads: Bool {
        get { lock.lock(); defer { lock.unlock() }; return _failPinReads }
        set { lock.lock(); _failPinReads = newValue; lock.unlock() }
    }
    /// Accounts written, in order.
    var writes: [String] { lock.lock(); defer { lock.unlock() }; return _writes }

    func set(_ secret: Data, account: String) throws {
        lock.lock(); _writes.append(account); lock.unlock()
        try inner.set(secret, account: account)
    }
    func get(account: String) throws -> Data? {
        if account == AwayKeyStore.pinAccount, failPinReads {
            throw TokenVaultError.keychain(errSecInteractionNotAllowed)
        }
        return try inner.get(account: account)
    }
    func remove(account: String) throws { try inner.remove(account: account) }
}

// MARK: - I1: a Keychain read that errors is not "no pin"

@MainActor
final class AwayKeychainFailureTests: XCTestCase {

    /// Enrolled, with the house pinned to DAC2 (commitment included).
    private func pinnedStore(_ items: PinFaultKeychain, house: FakeAwayHouse) async -> AwayKeyStore {
        let keys = AwayKeyStore(items: items)
        keys.keep(await fakeEnrolment(house: house, server: home))
        keys.pinHandshake(server: home)
        XCTAssertEqual(keys.pqPin(for: home)?.speaks, true)
        return keys
    }

    // (1) no dial, no DAC1, no pin break

    func testALockedKeychainDialsNothingAndIsNotAPinBreak() async {
        let house = FakeAwayHouse()
        let items = PinFaultKeychain()
        let keys = await pinnedStore(items, house: house)
        items.failPinReads = true
        let transport = FakeAwayTransport(house: house)
        let c = AwayChatController(keys: keys, transport: transport, version: "1.6.0", server: { home })
        c.homeChanged(atHome: false)
        c.chatOpened()
        let failed = await awayEventually { c.phase == .failed(AwayStrings.unreachable) }
        XCTAssertTrue(failed, "says it can't reach the house right now: \(c.phase)")
        XCTAssertEqual(transport.opens, 0, "nothing was dialled, neither DAC2 nor DAC1")
        let prefaces = await house.prefaces
        XCTAssertEqual(prefaces, [])
        items.failPinReads = false
        XCTAssertFalse(keys.pqLink(for: home).broken, "not a pin break")
        XCTAssertEqual(keys.pqPin(for: home)?.speaks, true)
        XCTAssertFalse(keys.needsRecheck(home))
        c.activeChanged(false)
    }

    func testTheNextConnectAfterTheKeychainOpensDialsAgain() async {
        let house = FakeAwayHouse()
        let items = PinFaultKeychain()
        let keys = await pinnedStore(items, house: house)
        items.failPinReads = true
        let transport = FakeAwayTransport(house: house)
        let c = AwayChatController(keys: keys, transport: transport, version: "1.6.0", server: { home })
        c.homeChanged(atHome: false)
        c.chatOpened()
        let failed = await awayEventually { c.phase == .failed(AwayStrings.unreachable) }
        XCTAssertTrue(failed)
        XCTAssertEqual(transport.opens, 0)
        items.failPinReads = false
        c.activeChanged(false)
        c.activeChanged(true)
        let dialled = await awayEventually { transport.opens >= 1 }
        XCTAssertTrue(dialled, "unlocked: the connect is tried again")
        c.activeChanged(false)
    }

    // (2) a status check on an unreadable pin accepts nothing

    func testAStatusCheckWithAnUnreadablePinAcceptsNoDocument() async {
        let house = FakeAwayHouse()
        let items = PinFaultKeychain()
        let keys = await pinnedStore(items, house: house)
        keys.markPinBroken(server: home)
        XCTAssertTrue(keys.pqLink(for: home).broken)
        let calls = AwayCalls()
        // The house signs a v1 document, which a pinned house must refuse.
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":true,"state":"ready"}"#)
        let (m, _) = awayModel(house, keys: keys, calls: calls)
        items.failPinReads = true
        await m.checkAtHome(force: true)
        XCTAssertFalse(calls.seen.contains("GET /api/away/status"), "no check runs on an unknown pin: \(calls.seen)")
        XCTAssertNil(m.status, "no document was accepted")
        items.failPinReads = false
        XCTAssertEqual(keys.pqPin(for: home)?.speaks, true, "still pinned")
        XCTAssertTrue(keys.pqLink(for: home).broken, "the broken mark was not cleared by a v1 pass")
    }

    // (3) a write after a failed read never wipes the pin

    func testNoWriteIsBuiltFromAFailedRead() async {
        let house = FakeAwayHouse()
        let items = PinFaultKeychain()
        let keys = await pinnedStore(items, house: house)
        let commitment = Data(repeating: 3, count: 32).base64EncodedString()
        XCTAssertNil(keys.pinSeen(commitment: commitment, server: home))
        let before = keys.pqPin(for: home)
        XCTAssertEqual(before, AwayPqPin(speaks: true, commitment: commitment))
        let written = items.writes.count

        items.failPinReads = true
        keys.recordConnection(server: home, dac2: false)
        keys.recordConnection(server: home, dac2: true)
        keys.markPinBroken(server: home)
        keys.clearPinBroken(server: home)
        keys.pinHandshake(server: home)
        _ = keys.pinSeen(commitment: commitment, server: home)
        XCTAssertEqual(items.writes.count, written, "nothing was written from a failed read")

        items.failPinReads = false
        XCTAssertEqual(keys.pqPin(for: home), before, "the pin survived, commitment and all")
        keys.recordConnection(server: home, dac2: true)
        XCTAssertEqual(keys.pqPin(for: home), before, "a good write keeps it")
        XCTAssertEqual(keys.pqLink(for: home).lastDAC2, true)
    }

    func testAnUnreadablePinShowsNoFutureProofLine() async {
        let house = FakeAwayHouse()
        let items = PinFaultKeychain()
        let keys = await pinnedStore(items, house: house)
        let (m, _) = awayModel(house, keys: keys)
        keys.recordConnection(server: home, dac2: true)
        XCTAssertNotNil(m.futureProofLine)
        items.failPinReads = true
        XCTAssertNil(m.futureProofLine, "no claim from a read that failed")
    }

    // (4) not found still means no pin

    func testNotFoundIsStillNoPin() async {
        let house = FakeAwayHouse()
        let items = PinFaultKeychain()
        let keys = AwayKeyStore(items: items)
        keys.keep(await fakeEnrolment(house: house, server: home))
        XCTAssertNil(keys.pqPin(for: home))
        XCTAssertFalse(keys.pqLink(for: home).broken)
        keys.recordConnection(server: home, dac2: false)
        XCTAssertEqual(keys.pqLink(for: home).lastDAC2, false, "a record is started from nothing, as before")
        XCTAssertNotEqual(keys.pqPin(for: home)?.speaks, true, "and it pins nothing")
        keys.pinHandshake(server: home)
        XCTAssertEqual(keys.pqPin(for: home)?.speaks, true)
        XCTAssertEqual(keys.pqLink(for: home).lastDAC2, false, "the record's other fields are kept")
    }

    func testASessionWhosePinCantBeReadDialsNothing() async throws {
        let house = FakeAwayHouse()
        let transport = FakeAwayTransport(house: house)
        let s = AwaySession(enrolment: await fakeEnrolment(house: house), transport: transport, version: "1.6.0",
                            pin: { throw AwayKeysUnavailable() })
        do {
            _ = try await s.connection()
            XCTFail("connected")
        } catch {
            XCTAssertEqual(error as? AwayKeysUnavailable, AwayKeysUnavailable())
            XCTAssertEqual(awayFailureLine(error), AwayStrings.unreachable)
        }
        XCTAssertEqual(transport.opens, 0)
        let prefaces = await house.prefaces
        XCTAssertEqual(prefaces, [])
    }

    func testAnUnpinnedHouseStillFallsBackToDAC1WhenTheKeychainReadsFine() async throws {
        let house = FakeAwayHouse()
        await house.setDac2(.off)
        let keys = AwayKeyStore(items: PinFaultKeychain())
        keys.keep(await fakeEnrolment(house: house, server: home))
        let transport = FakeAwayTransport(house: house)
        let c = AwayChatController(keys: keys, transport: transport, version: "1.6.0", server: { home })
        c.homeChanged(atHome: false)
        c.chatOpened()
        let ready = await awayEventually { c.phase == .ready }
        XCTAssertTrue(ready, "\(c.phase)")
        c.activeChanged(false)
    }
}

