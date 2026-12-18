import Foundation
import Observation

// ---------------------------------------------------------------------------
// The guest Wi-Fi card (1.6.0, API_REFERENCE §2.9a / §3.23a,
// `web/static/guest_wifi.jsx`): the guest network's name and password and a
// `WIFI:` QR code a phone camera joins from. An admin sets it on the
// dashboard (Settings → Household → Guest Wi-Fi, which this app links to).
//
// Home shows it to the household (a paired phone that isn't a shared
// screen), folded behind "Show the card", as the dashboard's Home does; a
// room phone shows it in room mode for the two minutes after "show" by
// voice (the `guest_wifi` part of `room_display`, ``RoomFeedGuestWifi``).
// The read sends the household token in its header, as every read here.
// ---------------------------------------------------------------------------

public enum GuestWifiStrings {
    public static let title = "Guest Wi-Fi"
    public static let show = "Show the card"
    public static let hide = "Hide the card"
    public static let network = "Network"
    public static let password = "Password"
    public static let noPassword = "No password needed"
    public static let pointCamera = "Point your phone's camera at the code to join."
    /// The QR code's accessible label (Android's).
    public static let qrLabel = "QR code to join the guest Wi-Fi"
    /// The card is saved but its password can't be opened on the server.
    public static let broken = "The saved password can't be read on this server (its key file is missing). "
        + "An admin can type it again in Settings → Household → Guest Wi-Fi."
}

/// The QR code's rows as the server sends them: one string per row, `#`
/// dark, no quiet zone.
public enum GuestWifiQR {
    /// A QR code is at most 177 modules a side (version 40).
    public static let maxSide = 177

    /// The rows when they are a grid of `#` (dark) and `.` (light)
    /// modules, every row as long, no bigger than a QR code can be; else
    /// nil (nothing is drawn rather than a code that scans to something
    /// else).
    public static func rows(_ raw: [String]?) -> [String]? {
        guard let raw, !raw.isEmpty, raw.count <= maxSide else { return nil }
        let width = raw[0].count
        guard (1...maxSide).contains(width) else { return nil }
        for row in raw {
            guard row.count == width, row.allSatisfy({ $0 == "#" || $0 == "." }) else { return nil }
        }
        return raw
    }

    /// Whether the module at (`x`, `y`) is dark.
    public static func dark(_ rows: [String], x: Int, y: Int) -> Bool {
        guard y >= 0, y < rows.count else { return false }
        let row = Array(rows[y])
        return x >= 0 && x < row.count && row[x] == "#"
    }
}

/// A guest Wi-Fi card (`Card` in §2.9a).
public struct GuestWifiCard: Equatable, Sendable, Decodable {
    public let ssid: String
    public let security: String?
    public let securityLabel: String?
    public let hidden: Bool
    /// Nil for an open network (or a broken card).
    public let password: String?
    /// The saved password can't be opened on the server.
    public let broken: Bool
    /// Checked by ``GuestWifiQR/rows(_:)``; nil: no code to draw.
    public let qr: [String]?

    public init(ssid: String, security: String? = nil, securityLabel: String? = nil, hidden: Bool = false,
                password: String? = nil, broken: Bool = false, qr: [String]? = nil) {
        self.ssid = ssid
        self.security = security
        self.securityLabel = securityLabel
        self.hidden = hidden
        self.password = password
        self.broken = broken
        self.qr = GuestWifiQR.rows(qr)
    }

    enum CodingKeys: String, CodingKey {
        case ssid, security, hidden, password, broken, qr
        case securityLabel = "security_label"
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ssid = try c.decode(String.self, forKey: .ssid)
        security = (try? c.decodeIfPresent(String.self, forKey: .security)) ?? nil
        securityLabel = (try? c.decodeIfPresent(String.self, forKey: .securityLabel)) ?? nil
        hidden = ((try? c.decodeIfPresent(Bool.self, forKey: .hidden)) ?? nil) ?? false
        let pw = (try? c.decodeIfPresent(String.self, forKey: .password)) ?? nil
        password = (pw?.isEmpty ?? true) ? nil : pw
        broken = ((try? c.decodeIfPresent(Bool.self, forKey: .broken)) ?? nil) ?? false
        qr = GuestWifiQR.rows((try? c.decodeIfPresent([String].self, forKey: .qr)) ?? nil)
    }
}

/// `GET /api/guest-wifi`: `{configured, card}`.
public struct GuestWifiAnswer: Equatable, Sendable, Decodable {
    public let configured: Bool
    public let card: GuestWifiCard?

    public init(configured: Bool = false, card: GuestWifiCard? = nil) {
        self.configured = configured
        self.card = card
    }

    enum CodingKeys: String, CodingKey { case configured, card }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        configured = ((try? c.decodeIfPresent(Bool.self, forKey: .configured)) ?? nil) ?? false
        card = (try? c.decodeIfPresent(GuestWifiCard.self, forKey: .card)) ?? nil
    }
}

/// Whether Home offers the card: the household only (a paired phone that
/// isn't a shared screen), as the dashboard's Home.
public func guestWifiOnHome(paired: Bool, shared: Bool) -> Bool { paired && !shared }

/// A guest Wi-Fi read, with the server it was read from.
public struct GuestWifiRead: Equatable, Sendable {
    public let server: String
    public let card: GuestWifiCard?
}

/// Home's guest Wi-Fi read: once when Home comes up, on the household's
/// phones only. Not set up, a refusal (`401`, `403`) or an older house
/// (`404`) is no card, and never raises the pairing screen.
@MainActor
@Observable
public final class GuestWifiModel {

    public static let path = "/api/guest-wifi"

    public let read: ApiRead<GuestWifiRead>
    private let container: AppContainer
    private var offered = false

    public init(container: AppContainer, clock: @Sendable @escaping () -> Int64 = TokenHealth.monotonicMs) {
        self.container = container
        let client = container.client
        let store = container.store
        read = ApiRead(in: container, clock: clock) {
            let server = store.serverURL
            return GuestWifiRead(server: server, card: try await GuestWifiModel.fetch(client))
        }
    }

    static func fetch(_ client: DomovoiClient) async throws -> GuestWifiCard? {
        let data: Data
        do throws(DomovoiError) {
            data = try await client.raw(method: "GET", path: path, trackPairing: false)
        } catch {
            if let failure = error.failure, failure.status != 429, (400..<500).contains(failure.status) { return nil }
            throw error
        }
        return (try? JSONDecoder().decode(GuestWifiAnswer.self, from: data))?.card
    }

    public func start(paired: Bool, shared: Bool) {
        offered = guestWifiOnHome(paired: paired, shared: shared)
        guard offered else {
            read.stop()
            return
        }
        read.refresh()
    }

    public func stop() { read.stop() }

    /// The card to offer: this server's, for the household, or nil.
    public var card: GuestWifiCard? {
        guard offered, let answer = read.data, answer.server == container.store.serverURL else { return nil }
        return answer.card
    }
}
