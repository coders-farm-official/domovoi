import Foundation
import XCTest
@testable import DomovoiKit

/// The phone's DAC2 against the house's REAL Python answerer: this
/// checkout's `domovoi/away/listener.py`, served on loopback by
/// `ios/scripts/away_pq_house.py` (no database, no core, no Tor; its header
/// says how to run both halves). Skipped unless `AWAY_PQ_CONFIG` names the
/// file that script wrote (xcodebuild passes it as `TEST_RUNNER_AWAY_PQ_CONFIG`).
final class AwayPqInteropTests: XCTestCase {

    struct Config: Decodable {
        let port: UInt16
        let house_public_hex: String
        let fresh_private_hex: String
        let pinned_private_hex: String
        let rekey_frames: Int
    }

    private func config() throws -> (Config, URL) {
        guard let path = ProcessInfo.processInfo.environment["AWAY_PQ_CONFIG"] else {
            throw XCTSkip("AWAY_PQ_CONFIG is not set: no loopback DAC2 house to talk to")
        }
        let url = URL(fileURLWithPath: path)
        return (try JSONDecoder().decode(Config.self, from: Data(contentsOf: url)), url)
    }

    private func events(_ url: URL) -> [[String: String]] {
        let text = (try? String(contentsOf: URL(fileURLWithPath: url.path + ".events"), encoding: .utf8)) ?? ""
        return text.split(separator: "\n").compactMap {
            try? JSONSerialization.jsonObject(with: Data($0.utf8)) as? [String: String]
        }
    }

    private func connection(_ c: Config, key: String, preface: AwayPreface, pingEvery: Double = 45) async throws -> AwayConnection {
        let transport = DirectAwayTransport(host: "127.0.0.1", port: c.port)
        let stream = try await transport.open(AwayEndpoint(onion: String(repeating: "a", count: 56) + ".onion", port: 80),
                                              clientAuth: AwayClientAuthKey(privateKey: Data(count: 32)))
        let conn = AwayConnection(stream: stream, phoneKey: try NoiseKeyPair(privateKey: AwayHex.data(key)),
                                  housePublicKey: AwayHex.data(c.house_public_hex), version: "1.6.0",
                                  pingEvery: pingEvery, preface: preface)
        _ = try await conn.open(timeout: 10)
        return conn
    }

    private func enrolment(_ c: Config, key: String) throws -> AwayEnrolment {
        let pair = try NoiseKeyPair(privateKey: AwayHex.data(key))
        return AwayEnrolment(server: "http://192.168.1.20:6369", torAuthPrivate: NoiseKeyPair.generate().privateKey,
                             noisePrivate: pair.privateKey, onion: String(repeating: "a", count: 56) + ".onion",
                             port: 80, houseNoisePublic: AwayHex.data(c.house_public_hex), proto: 1)
    }

    func testTheAppDoesARealDAC2AgainstTheHousesPythonAnswererAndTheHousePinsIt() async throws {
        try requireMlKem()
        let (c, url) = try config()
        let conn = try await connection(c, key: c.fresh_private_hex, preface: .hybrid)
        let hybrid = await conn.isHybrid
        let hello = await conn.hello
        XCTAssertTrue(hybrid)
        XCTAssertEqual(hello, AwayHouseHello(proto: 2, maxPicture: 1_048_576))
        // The house reports the completed DAC2 so core pins the phone.
        try await Task.sleep(for: .milliseconds(500))
        let pins = events(url).filter { $0["event"] == "away_pq_pin" }
        XCTAssertGreaterThanOrEqual(pins.count, 1)
        XCTAssertEqual(pins.last?["device"], "phone-fresh")
        XCTAssertEqual(pins.last?["how"], "dac2")
        await conn.close()
    }

    func testRekeyBothWaysAgainstTheRealHouse() async throws {
        try requireMlKem()
        let (c, _) = try config()
        // The phone rekeys every 4 frames (REKEY, the last under the old key);
        // the house every `rekey_frames` of its own (HOUSE_REKEY before its
        // next message). Twenty PINGs and twenty PONGs each way cross several
        // rekeys: a key out of step on either side would end the connection.
        let conn = try await connection(c, key: c.fresh_private_hex, preface: .hybrid, pingEvery: 0.1)
        await conn.setRekeyFrames(4)
        try await Task.sleep(for: .milliseconds(2300))
        let open = await conn.isOpen
        let closed = await conn.closed
        XCTAssertTrue(open, "closed: \(String(describing: closed))")
        let sent = await conn.rekeysSent, read = await conn.rekeysReceived
        XCTAssertGreaterThanOrEqual(sent, 3, "this phone's REKEYs")
        XCTAssertGreaterThanOrEqual(read, 2, "the house's HOUSE_REKEYs")
        XCTAssertNil(closed)
        await conn.close()
    }

    func testADAC1FromAPhoneThatPinnedDAC2IsRefusedBeforeMessage2() async throws {
        try requireMlKem()
        let (c, url) = try config()
        // The fresh phone completed DAC2 above (or does now): pinned at the house.
        let first = try await connection(c, key: c.fresh_private_hex, preface: .hybrid)
        await first.close()
        let pinsBefore = events(url).filter { $0["event"] == "away_pq_pin" }.count
        for key in [c.fresh_private_hex, c.pinned_private_hex] {
            do {
                _ = try await connection(c, key: key, preface: .classic)
                XCTFail("DAC1 was answered")
            } catch let closed as AwayClosed {
                XCTAssertEqual(closed, .silent, "closed before message 2")
            }
        }
        XCTAssertEqual(events(url).filter { $0["event"] == "away_pq_pin" }.count, pinsBefore, "no new pin")
    }

    func testAPinnedPhoneSessionGoesDAC2AndNeverSaysDAC1() async throws {
        try requireMlKem()
        let (c, _) = try config()
        let transport = DirectAwayTransport(host: "127.0.0.1", port: c.port)
        let pin = AwayPqPin(speaks: true)
        let session = AwaySession(enrolment: try enrolment(c, key: c.pinned_private_hex), transport: transport,
                                  version: "1.6.0", handshakeTimeout: 10, pin: { pin })
        let conn = try await session.connection()
        let hybrid = await conn.isHybrid
        XCTAssertTrue(hybrid)
        await session.stop()
    }
}
