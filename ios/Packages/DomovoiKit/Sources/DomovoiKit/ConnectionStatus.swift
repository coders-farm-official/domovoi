import Foundation

/// What the phone is doing about its connection to the house, right now.
///
/// Settings → Server and the Home header's live pill both say this, so the
/// two cannot disagree. It is **not** the live socket alone: that is false for
/// a phone that is still dialling, and for one that is pairing, and a status
/// that only read the socket said "not connected" through both (the owner's
/// first-install finding, 2026-12-28).
///
/// "Not connected" is only for when nothing is being tried and the last try
/// failed, or there is nothing to try (a held identity, a refused token).
public enum ConnectionStatus: Equatable, Sendable {
    /// The live socket is up.
    case connected
    /// A try is under way: dialling, or waiting out the grace before the
    /// house is called out of reach.
    case connecting
    /// A pasted token is being checked with the house.
    case pairing
    /// The house answered and proved itself; it wants the household token and
    /// none is held. The pairing screen is what asks for it.
    case needsToken
    /// Nothing is being tried and the last try failed (or none can be made).
    case notConnected

    /// A try is in progress (so "not connected" would be untrue).
    public var isTrying: Bool { self == .connecting || self == .pairing }
}

/// The words, in one place.
public enum ConnectionStatusStrings {
    public static let connecting = "connecting\u{2026}"
    public static let pairing = "pairing\u{2026}"
    public static let needsToken = "needs the household token"

    /// What the Home header's dot explains while a try is under way.
    public static let explainConnecting = "connecting to your house\u{2026}"
    public static let explainPairing = "pairing this phone\u{2026}"
}

extension ConnectionStatus {

    /// Settings → Server's word.
    public var serverWord: String {
        switch self {
        case .connected: return ShellStrings.connected
        case .connecting: return ConnectionStatusStrings.connecting
        case .pairing: return ConnectionStatusStrings.pairing
        case .needsToken: return ConnectionStatusStrings.needsToken
        case .notConnected: return ShellStrings.notConnected
        }
    }
}

/// The decision, as a function of what the shell knows.
///
/// The order is the specification: a live socket beats everything; a token
/// check under way beats the failures (it is a try); a held identity or a
/// refused token is "not connected" because nothing is being tried; an
/// unpaired phone whose house has answered is ``ConnectionStatus/needsToken``;
/// an out-of-reach verdict is "not connected"; everything else is a try.
public func connectionStatus(
    serverURL: String,
    socketUp: Bool,
    pairingCheckRunning: Bool,
    paired: Bool,
    tokenNeeded: Bool,
    unreachable: Bool,
    held: Bool
) -> ConnectionStatus {
    if ServerCredentials.isBlank(serverURL) { return .notConnected }
    if socketUp { return .connected }
    if pairingCheckRunning { return .pairing }
    if held { return .notConnected }
    if !paired && tokenNeeded { return .needsToken }
    if unreachable { return .notConnected }
    return .connecting
}
