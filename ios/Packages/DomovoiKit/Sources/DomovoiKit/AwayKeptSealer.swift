import CryptoKit
import Foundation
import Security
import Synchronization

/// What seals the away outbox's files (``AwayKeptStore``): AES-256-GCM under
/// a key of its own.
///
/// Android seals the same files under a hardware-keystore key of their own
/// (`AwayKeptStore.kt`, `KEY_ALIAS`). The iPhone's equivalent is a random
/// 256-bit key held in the Keychain, in the class the away keys use
/// (``AwayKeychain``: `kSecAttrAccessibleWhenUnlockedThisDeviceOnly`, never
/// synchronised, so never in a backup and never on another phone). The key is
/// its own item (its own service and account), so wiping the away keys and
/// wiping the outbox are separate things.
public protocol AwayKeptSealer: Sendable {
    /// `plain`, sealed, bound to `context` (the file's name: a blob moved to
    /// another name does not open there). Throws
    /// ``AwayKeptSealError/unavailable`` when the key can't be made or read
    /// just now.
    func seal(_ plain: Data, context: Data) throws -> Data
    /// What ``seal(_:)`` made, opened. ``AwayKeptSealError/unreadableForGood``
    /// when this key did not seal it (or it is cut off); ``AwayKeptSealError/unavailable``
    /// when the key can't be read just now (a locked phone): try again later.
    func open(_ sealed: Data, context: Data) throws -> Data
    /// Forget the key (the whole outbox was wiped): a later seal makes a new
    /// one. Nothing for a sealer that has none.
    func dropKey()
}

extension AwayKeptSealer {
    public func dropKey() {}
    public func seal(_ plain: Data, context name: String) throws -> Data { try seal(plain, context: Data(name.utf8)) }
    public func open(_ sealed: Data, context name: String) throws -> Data { try open(sealed, context: Data(name.utf8)) }
}

public enum AwayKeptSealError: Error, Equatable, Sendable {
    case unavailable
    case unreadableForGood
}

/// ``AwayKeptSealer`` over a ``KeychainItems`` (the real Keychain in the
/// app, ``InMemoryKeychain`` in a test).
public final class KeychainAwayKeptSealer: AwayKeptSealer {
    /// Its own Keychain service: not the away keys' (``AwayKeychain/service``).
    public static let service = "org.codersfarm.domovoi.away-outbox"
    static let account = "seal-key"

    /// The associated data of every sealed file, before its file name: a blob
    /// of another kind (or another version) does not open here. v2: the file
    /// name is part of it (v1 was a constant, and never shipped).
    static let aad = Data("domovoi-away-outbox-v2".utf8)

    private let items: any KeychainItems
    private let cached = Mutex<SymmetricKey?>(nil)

    public init(items: any KeychainItems) {
        self.items = items
    }

    /// The app's: the away keys' class, in a service of its own.
    public static func forApp() -> KeychainAwayKeptSealer {
        KeychainAwayKeptSealer(items: AwayKeychain(service: service))
    }

    private func key(create: Bool) throws -> SymmetricKey? {
        try cached.withLock { held in
            if let held { return held }
            let stored: Data?
            do { stored = try items.get(account: Self.account) } catch { throw AwayKeptSealError.unavailable }
            if let stored {
                // Not a key of ours: nothing sealed under it can be opened.
                guard stored.count == 32 else { throw AwayKeptSealError.unreadableForGood }
                let key = SymmetricKey(data: stored)
                held = key
                return key
            }
            guard create else { return nil }
            let fresh = SymmetricKey(size: .bits256)
            let data = fresh.withUnsafeBytes { Data($0) }
            do { try items.set(data, account: Self.account) } catch { throw AwayKeptSealError.unavailable }
            held = fresh
            return fresh
        }
    }

    public func seal(_ plain: Data, context: Data) throws -> Data {
        guard let key = try key(create: true) else { throw AwayKeptSealError.unavailable }
        do {
            // `combined` is only nil for a nonce that isn't 12 bytes: never
            // an empty blob written as if it were sealed.
            guard let combined = try AES.GCM.seal(plain, using: key, authenticating: Self.aad + context).combined else {
                throw AwayKeptSealError.unavailable
            }
            return combined
        } catch {
            throw AwayKeptSealError.unavailable
        }
    }

    public func open(_ sealed: Data, context: Data) throws -> Data {
        // No key at all: whatever was sealed is gone for good (a restore
        // onto another phone, a Keychain reset), never "try later".
        guard let key = try key(create: false) else { throw AwayKeptSealError.unreadableForGood }
        do {
            let box = try AES.GCM.SealedBox(combined: sealed)
            return try AES.GCM.open(box, using: key, authenticating: Self.aad + context)
        } catch {
            throw AwayKeptSealError.unreadableForGood
        }
    }

    /// Forget the key (the whole outbox was wiped): a later seal makes a new one.
    public func dropKey() {
        cached.withLock { $0 = nil }
        try? items.remove(account: Self.account)
    }
}

/// One thing run on the outbox's ordered queue, awaited or not.
public final class AwayJob<T: Sendable>: Sendable {
    private struct State {
        var result: T?
        var waiters: [CheckedContinuation<T, Never>] = []
    }

    private let state = Mutex(State())

    init() {}

    func finish(_ value: T) {
        let waiting = state.withLock { s -> [CheckedContinuation<T, Never>] in
            s.result = value
            let w = s.waiters
            s.waiters = []
            return w
        }
        for w in waiting { w.resume(returning: value) }
    }

    /// The result, once the queue has run it.
    public var value: T {
        get async {
            await withCheckedContinuation { (c: CheckedContinuation<T, Never>) in
                let done = state.withLock { s -> T? in
                    if let r = s.result { return r }
                    s.waiters.append(c)
                    return nil
                }
                if let done { c.resume(returning: done) }
            }
        }
    }
}
