import Foundation
import Observation

// ---------------------------------------------------------------------------
// "Is my house OK?" on Home (1.6.0): the server's one sentence from what the
// house already knows (`GET /api/house-check`, `domovoi/house_check.py`),
// as the web's `HomeHouseCheck` (`web/static/home.jsx`). Device read, so
// only a paired phone asks. The server follows "Who sees problems" itself (a
// count only, or nothing at all, for a household member); a shared screen
// shows the count at most, as Health does. The details are on Settings →
// Health.
// ---------------------------------------------------------------------------

public enum HomeHouseCheckStrings {
    /// The card's title, the web's.
    public static let title = "is my house OK?"
    /// The link to Settings → Health.
    public static let details = "details"
    public static let fine = "Everything looks fine."
    /// A shared screen's count: "2 things need attention."
    public static func needAttention(_ n: Int) -> String {
        "\(plural(n, "thing needs", "things need")) attention."
    }
}

/// The parts of `GET /api/house-check` the card reads.
public struct HouseCheckDoc: Equatable, Sendable, Decodable {
    public let ok: Bool?
    public let summary: String?
    public let attention: Int?
    public let audience: String?
    /// The checks' tones only (`ok`, `warn`, `err`, `idle`, `info`).
    public let tones: [String]

    public init(ok: Bool? = nil, summary: String? = nil, attention: Int? = nil, audience: String? = nil,
                tones: [String] = []) {
        self.ok = ok
        self.summary = summary
        self.attention = attention
        self.audience = audience
        self.tones = tones
    }

    private struct Check: Decodable {
        let tone: String?
    }

    enum CodingKeys: String, CodingKey { case ok, summary, attention, audience, checks }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? nil
        summary = (try? c.decodeIfPresent(String.self, forKey: .summary)) ?? nil
        attention = (try? c.decodeIfPresent(Int.self, forKey: .attention)) ?? nil
        audience = (try? c.decodeIfPresent(String.self, forKey: .audience)) ?? nil
        let checks = ((try? c.decodeIfPresent([Check?].self, forKey: .checks)) ?? nil) ?? []
        tones = checks.compactMap { $0?.tone }
    }
}

/// The card's one line, or nil for no card (`HomeHouseCheckLine`): no
/// answer, no sentence, `audience: none` or `ok: null`. The tone is ok, err
/// when any check is an error, else warn. A shared screen says only whether
/// all is fine, or how many things need attention.
public func homeHouseCheckLine(_ doc: HouseCheckDoc?, shared: Bool) -> (tone: HealthTone, text: String)? {
    guard let doc, let summary = doc.summary, doc.audience != "none", let ok = doc.ok else { return nil }
    let tone: HealthTone = ok ? .ok : (doc.tones.contains("err") ? .err : .warn)
    guard shared else { return (tone, summary) }
    return (tone, ok ? HomeHouseCheckStrings.fine : HomeHouseCheckStrings.needAttention(max(0, doc.attention ?? 0)))
}

/// A house-check read, with the server it was read from.
public struct HouseCheckRead: Equatable, Sendable {
    public let server: String
    public let doc: HouseCheckDoc?
}

/// The read and its timing: on a paired phone only, at Home's start and
/// every minute while Home is on screen (the dashboard's `HOME_HEALTH_MS`).
/// A refusal (`401`, `403`, `404`: an older house) is no card, and never
/// raises the pairing screen.
@MainActor
@Observable
public final class HouseCheckModel {

    public static let path = "/api/house-check"
    public static let everyMs: Int64 = 60_000

    public let read: ApiRead<HouseCheckRead>

    private let container: AppContainer
    private var paired = false
    @ObservationIgnored private var loop: Task<Void, Never>?

    public init(container: AppContainer, clock: @Sendable @escaping () -> Int64 = TokenHealth.monotonicMs) {
        self.container = container
        let client = container.client
        let store = container.store
        read = ApiRead(in: container, clock: clock) {
            let server = store.serverURL
            return HouseCheckRead(server: server, doc: try await HouseCheckModel.fetch(client))
        }
    }

    static func fetch(_ client: DomovoiClient) async throws -> HouseCheckDoc? {
        let data: Data
        do throws(DomovoiError) {
            data = try await client.raw(method: "GET", path: path, trackPairing: false)
        } catch {
            if let failure = error.failure, failure.status != 429, (400..<500).contains(failure.status) { return nil }
            throw error
        }
        return try? JSONDecoder().decode(HouseCheckDoc.self, from: data)
    }

    /// Home appeared, or the phone's pairing changed.
    public func start(paired: Bool) {
        self.paired = paired
        loop?.cancel()
        guard paired else {
            read.stop()
            return
        }
        loop = Task { @MainActor [weak self] in
            while !Task.isCancelled {
                self?.read.refresh()
                try? await Task.sleep(for: .milliseconds(HouseCheckModel.everyMs))
            }
        }
    }

    public func stop() {
        loop?.cancel()
        loop = nil
        read.stop()
    }

    /// The card's doc: this server's, on a paired phone, or nil.
    public var doc: HouseCheckDoc? {
        guard paired, let answer = read.data, answer.server == container.store.serverURL else { return nil }
        return answer.doc
    }
}
