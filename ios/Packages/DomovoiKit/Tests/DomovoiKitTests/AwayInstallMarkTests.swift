import Foundation
import XCTest
@testable import DomovoiKit

/// Deleting the app leaves its Keychain items behind, so a reinstall that
/// added the same address again came back with away chat enrolled. The first
/// launch of an install (no mark in `UserDefaults`) wipes away chat's keys
/// before anything reads them.
final class AwayInstallMarkTests: XCTestCase {

    private let server = "http://192.168.1.20:6369"

    private func enrolment() -> AwayEnrolment {
        AwayEnrolment(server: server, torAuthPrivate: NoiseKeyPair.generate().privateKey,
                      noisePrivate: NoiseKeyPair.generate().privateKey,
                      onion: String(repeating: "a", count: 56) + ".onion", port: 80,
                      houseNoisePublic: NoiseKeyPair.generate().publicKey, proto: 1)
    }

    /// What a deleted install left: the item in the Keychain and no mark.
    func testAFreshInstallWipesTheKeysAnEarlierInstallLeft() {
        let keychain = InMemoryKeychain()
        XCTAssertTrue(AwayKeyStore(items: keychain).keep(enrolment()))
        let mark = SavedStateBox()
        let reinstalled = AwayKeyStore(items: keychain)
        reinstalled.wipeIfFreshInstall(mark: mark)
        XCTAssertNil(reinstalled.enrolment(for: server), "away chat came back after a reinstall")
        XCTAssertNotNil(mark.read(), "the install was not marked")
    }

    /// Every later launch keeps them.
    func testALaterLaunchKeepsTheKeys() {
        let keychain = InMemoryKeychain()
        let mark = SavedStateBox()
        let first = AwayKeyStore(items: keychain)
        first.wipeIfFreshInstall(mark: mark)
        XCTAssertTrue(first.keep(enrolment()))
        let next = AwayKeyStore(items: keychain)
        next.wipeIfFreshInstall(mark: mark)
        XCTAssertNotNil(next.enrolment(for: server))
    }

    /// A Keychain that refuses the removal (locked) leaves the mark unwritten,
    /// so the next launch tries again.
    func testALockedKeychainIsTriedAgainNextLaunch() {
        final class Refusing: KeychainItems, @unchecked Sendable {
            let inner = InMemoryKeychain()
            var refuse = true
            func set(_ secret: Data, account: String) throws { try inner.set(secret, account: account) }
            func get(account: String) throws -> Data? { try inner.get(account: account) }
            func remove(account: String) throws {
                if refuse { throw TokenVaultError.keychain(errSecInteractionNotAllowed) }
                try inner.remove(account: account)
            }
        }
        let keychain = Refusing()
        XCTAssertTrue(AwayKeyStore(items: keychain).keep(enrolment()))
        let mark = SavedStateBox()
        AwayKeyStore(items: keychain).wipeIfFreshInstall(mark: mark)
        XCTAssertNil(mark.read())
        keychain.refuse = false
        let later = AwayKeyStore(items: keychain)
        later.wipeIfFreshInstall(mark: mark)
        XCTAssertNil(later.enrolment(for: server))
        XCTAssertNotNil(mark.read())
    }
}
