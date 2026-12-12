import Foundation
import XCTest
@testable import DomovoiKit

/// Testing rerun item 16, case 5: an iPhone build that reports app version
/// "1.0.0" and does NOT speak DAC2 (it sends a DAC1 hello) is refused away
/// by the house, before message 2, and the house logs `away_pq_pin` with
/// `how` `version` (the house's `DAC2_FIRST_VERSION` is
/// `{android: "1.6.0", iphone: "1.0.0"}` on this head).
///
/// The house is `domovoi/away/listener.py` itself, served on loopback by
/// `ios/scripts/away_pq_house.py` (no database, no Tor). Skipped unless
/// `AWAY_PQ_CONFIG` names its config file (`TEST_RUNNER_AWAY_PQ_CONFIG`).
/// The phone key used here (`version_private_hex`) is one the house has never
/// pinned and never completed DAC2 with, so only the version can refuse it.
final class AwayCardProofVersionRefusalTests: XCTestCase {

    struct Config: Decodable {
        let port: UInt16
        let house_public_hex: String
        let version_private_hex: String
    }

    func testAnIPhone100DAC1HelloIsRefusedBeforeMessage2AndTheHouseLogsHowVersion() async throws {
        try requireMlKem()
        guard let path = ProcessInfo.processInfo.environment["AWAY_PQ_CONFIG"] else {
            throw XCTSkip("AWAY_PQ_CONFIG is not set: no loopback DAC2 house to talk to")
        }
        let configURL = URL(fileURLWithPath: path)
        let c = try JSONDecoder().decode(Config.self, from: Data(contentsOf: configURL))
        let transport = DirectAwayTransport(host: "127.0.0.1", port: c.port)
        let stream = try await transport.open(AwayEndpoint(onion: String(repeating: "a", count: 56) + ".onion", port: 80),
                                              clientAuth: AwayClientAuthKey(privateKey: Data(count: 32)))
        // An iPhone build from before DAC2: app version 1.0.0, DAC1 preface.
        let conn = AwayConnection(stream: stream, phoneKey: try NoiseKeyPair(privateKey: AwayHex.data(c.version_private_hex)),
                                  housePublicKey: AwayHex.data(c.house_public_hex), version: "1.0.0",
                                  pingEvery: 45, preface: .classic)
        do {
            _ = try await conn.open(timeout: 10)
            XCTFail("the house answered a DAC1 hello from an iPhone 1.0.0")
        } catch let closed as AwayClosed {
            XCTAssertEqual(closed, .silent, "closed before message 2")
        }
        try await Task.sleep(for: .milliseconds(500))
        let text = (try? String(contentsOf: URL(fileURLWithPath: path + ".events"), encoding: .utf8)) ?? ""
        let events = text.split(separator: "\n").compactMap {
            try? JSONSerialization.jsonObject(with: Data($0.utf8)) as? [String: String]
        }
        let pins = events.filter { $0["event"] == "away_pq_pin" && $0["device"] == "phone-version" }
        XCTAssertEqual(pins.count, 1)
        XCTAssertEqual(pins.first?["how"], "version", "the house's log line: away_pq_pin how=version")
        print("CARD-PROOF case 5: house log line: \(text.split(separator: "\n").filter { $0.contains("phone-version") }.joined())")
    }
}
