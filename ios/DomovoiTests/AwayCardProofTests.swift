import CryptoKit
import SwiftUI
import XCTest
@testable import Domovoi
@testable import DomovoiKit

/// Testing rerun item 16, cases 1 to 4: the Settings card ("Chat from away",
/// `AwayChatSettingsCard`) shows the right DAC2 line, rendered to a PNG.
///
/// What is real: the house's `domovoi/away/listener.py`, served on loopback by
/// `ios/scripts/away_pq_house.py`; the app's real `ShellModel`, its `AwayModel`
/// and key store, a real DAC1 or DAC2 connection to that listener (over the
/// DEBUG-only direct transport), and the app's real card view, rendered with
/// `ImageRenderer`. What is faked: Tor (loopback TCP instead), and the house's
/// dashboard (`ProofDashboard`, a `URLProtocol`: `/api/capabilities` for
/// `server_version`, and a signed `/api/away/status` for the home check).
///
/// Skipped unless `AWAY_PQ_CONFIG` names the script's config file
/// (`TEST_RUNNER_AWAY_PQ_CONFIG`). The PNGs go to `CARD_PROOF_DIR`
/// (`TEST_RUNNER_CARD_PROOF_DIR`) as `line1.png` to `line4.png`.
///
/// No production code is touched: everything here is test code.
@MainActor
final class AwayCardProofTests: XCTestCase {

    private let home = "http://192.168.1.20:6369"
    private let line1 = "Chat from away is future-proof."
    private let line2 = "Your house needs a Domovoi update for future-proof chat from away. Chat still works and is still encrypted."
    private let line3 = "Your house couldn't turn on future-proof chat \u{2014} restarting it usually fixes this"
    private let line4 = "Your house used to have future-proof protection and now doesn't. Connect on your home Wi-Fi to check it."

    struct House: Decodable {
        let port: UInt16
        let house_public_hex: String
        let phone_private_hex: String
    }

    struct Config: Decodable {
        let port: UInt16
        let house_public_hex: String
        let fresh_private_hex: String
        let houses: [String: House]
    }

    private func config() throws -> (Config, String) {
        guard let path = ProcessInfo.processInfo.environment["AWAY_PQ_CONFIG"] else {
            throw XCTSkip("AWAY_PQ_CONFIG is not set: no loopback house to talk to")
        }
        return (try JSONDecoder().decode(Config.self, from: Data(contentsOf: URL(fileURLWithPath: path))), path)
    }

    // MARK: the rig

    private func needMlKem() throws {
        guard AwayPq.available else { throw XCTSkip("ML-KEM library not linked on this platform") }
    }

    private func hexData(_ hex: String) -> Data {
        var out = Data(); var i = hex.startIndex
        while i < hex.endIndex { let j = hex.index(i, offsetBy: 2); out.append(UInt8(hex[i..<j], radix: 16)!); i = j }
        return out
    }

    @MainActor private struct Rig {
        let shell: ShellModel
        let keys: AwayKeyStore
        let enrolment: AwayEnrolment
        var away: AwayModel { shell.away }
    }

    /// The real shell over a container whose transport is the loopback
    /// listener at `port` and whose HTTP is the fake dashboard, with this
    /// phone's keys already kept (the house's phone list holds them).
    private func rig(port: UInt16, housePublic: String, phoneKey: String, serverVersion: String) throws -> Rig {
        ProofDashboard.serverVersion = serverVersion
        let store = InMemoryShellStore(serverURL: home)
        store.trustBook.pins[try XCTUnwrap(IdentityGate.pinKey(home))] = ProofDashboard.pin
        let keys = AwayKeyStore()
        let cfg = DomovoiClient.defaultConfiguration()
        cfg.protocolClasses = [ProofDashboard.self]
        cfg.timeoutIntervalForRequest = 5
        let container = AppContainer(
            store: store,
            vault: TokenVault(items: InMemoryKeychain()),
            lock: HouseholdLock(),
            configuration: cfg,
            awayKeys: keys,
            awayTransport: DirectAwayTransport(host: "127.0.0.1", port: port)
        )
        let shell = ShellModel(
            container: container,
            deviceSelf: { DeviceSelf(deviceID: "ios-proof", name: "iPhone", userAgent: "Domovoi-iOS-proof") },
            probe: { true },
            serverAnsweredAtStart: true
        )
        let e = AwayEnrolment(server: ServerCredentials.normalize(home), torAuthPrivate: NoiseKeyPair.generate().privateKey,
                              noisePrivate: try NoiseKeyPair(privateKey: hexData(phoneKey)).privateKey,
                              onion: String(repeating: "a", count: 56) + ".onion", port: 80,
                              houseNoisePublic: hexData(housePublic), proto: 1)
        XCTAssertTrue(keys.keep(e))
        ProofDashboard.enrolment = e
        ProofDashboard.deviceID = "ios-proof"
        return Rig(shell: shell, keys: keys, enrolment: e)
    }

    private func waitFor(_ what: String, _ timeout: Double = 20, _ condition: () -> Bool) async throws {
        let end = Date().addingTimeInterval(timeout)
        while Date() < end {
            if condition() { return }
            try await Task.sleep(for: .milliseconds(50))
        }
        XCTFail("timed out: \(what)")
    }

    /// Away from home with the chat open: the model dials the house itself.
    private func dialAway(_ r: Rig) async throws {
        r.away.controller.homeChanged(atHome: false)
        r.away.controller.chatOpened()
        try await waitFor("the first connection settles") {
            if case .failed = r.away.controller.phase { return true }
            return r.away.controller.phase == .ready
        }
    }

    private func hangUp(_ r: Rig) async throws {
        r.away.controller.chatClosed()
        r.away.controller.homeChanged(atHome: true)
        try await waitFor("the session stops") { !r.away.controller.running }
    }

    private func outputDir() -> URL {
        let path = ProcessInfo.processInfo.environment["CARD_PROOF_DIR"] ?? NSTemporaryDirectory()
        return URL(fileURLWithPath: path, isDirectory: true)
    }

    /// The real card, for this model state, as a PNG.
    private func render(_ r: Rig, as name: String) throws {
        let card = AwayChatSettingsCard(model: r.shell)
            .padding(16)
            .frame(width: 390)
            .background(Color.white)
            .environment(\.colorScheme, .light)
        let renderer = ImageRenderer(content: card)
        renderer.scale = 3
        let image = try XCTUnwrap(renderer.uiImage, "the card didn't render")
        let png = try XCTUnwrap(image.pngData())
        let dir = outputDir()
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        try png.write(to: dir.appendingPathComponent(name))
        let attachment = XCTAttachment(data: png, uniformTypeIdentifier: "public.png")
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
        print("CARD-PROOF \(name): futureProofLine = \(r.away.futureProofLine ?? "nil")")
    }

    // MARK: case 1

    func testLine1_ADAC2ConnectionCompleted() async throws {
        try needMlKem()
        let (c, _) = try config()
        let r = try rig(port: c.port, housePublic: c.house_public_hex, phoneKey: c.fresh_private_hex, serverVersion: "1.6.0")
        try await dialAway(r)
        XCTAssertEqual(r.away.controller.phase, .ready)
        XCTAssertTrue(r.away.controller.hybridLink, "the real listener answered DAC2")
        XCTAssertEqual(r.away.futureProofLine, line1)
        try render(r, as: "line1.png")
        r.away.controller.chatClosed()
    }

    // MARK: case 2

    func testLine2_AnUnpinnedHouseBelow160AnswersDAC1Only() async throws {
        let (c, _) = try config()
        let old = try XCTUnwrap(c.houses["old"])
        // The "old" house: the real listener with `pq_house` false (what a
        // 1.5.x house, or one whose ML-KEM check failed, answers): it closes
        // on a DAC2 preface and answers DAC1.
        let r = try rig(port: old.port, housePublic: old.house_public_hex, phoneKey: old.phone_private_hex, serverVersion: "1.5.1")
        try await dialAway(r)
        XCTAssertEqual(r.away.controller.phase, .ready, "a DAC1 connection")
        XCTAssertFalse(r.away.controller.hybridLink)
        XCTAssertEqual(r.away.futureProofLine, line2)
        try render(r, as: "line2.png")
        r.away.controller.chatClosed()
    }

    // MARK: case 3

    func testLine3_A160HouseSignedAV1DocumentAtTheHomeCheck() async throws {
        let (c, _) = try config()
        let old = try XCTUnwrap(c.houses["old"])
        // A 1.6.0 house whose own DAC2 check failed: it answers DAC1 (the
        // "old" listener), and its dashboard says 1.6.0 and signs a v1
        // status document.
        let r = try rig(port: old.port, housePublic: old.house_public_hex, phoneKey: old.phone_private_hex, serverVersion: "1.6.0")
        try await dialAway(r)
        XCTAssertEqual(r.away.futureProofLine, line2, "before the home check")
        try await hangUp(r)
        await r.shell.refreshCapabilities()
        XCTAssertEqual(r.shell.capabilities.serverVersion, "1.6.0")
        await r.away.checkAtHome(force: true)
        XCTAssertEqual(r.away.futureProofLine, line3)
        try render(r, as: "line3.png")
    }

    // MARK: case 4

    func testLine4_PinnedThenDAC2ClosedBeforeMessage2() async throws {
        try needMlKem()
        let (c, path) = try config()
        let flip = try XCTUnwrap(c.houses["flip"])
        let r = try rig(port: flip.port, housePublic: flip.house_public_hex, phoneKey: flip.phone_private_hex, serverVersion: "1.6.0")
        // 1: a real DAC2 connection: the phone is pinned.
        try await dialAway(r)
        XCTAssertTrue(r.away.controller.hybridLink)
        XCTAssertEqual(r.away.futureProofLine, line1)
        XCTAssertEqual(r.keys.pqPin(for: home)?.speaks, true)
        try await hangUp(r)
        // 2: the house stops speaking DAC2 (the real listener now treats a
        // DAC2 preface as unknown and closes before message 2).
        FileManager.default.createFile(atPath: path + ".flip.off", contents: Data())
        try await waitFor("the house stops speaking DAC2") { !FileManager.default.fileExists(atPath: path + ".flip.off") }
        try await Task.sleep(for: .milliseconds(400))
        // 3: the pinned phone dials again: DAC2 closed before message 2.
        try await dialAway(r)
        try await waitFor("the pin is marked broken") { r.keys.pqLink(for: self.home).broken }
        XCTAssertEqual(r.away.futureProofLine, line4)
        XCTAssertEqual(r.keys.pqPin(for: home)?.speaks, true, "still pinned: never falls back to DAC1")
        try render(r, as: "line4.png")
        r.away.controller.chatClosed()
    }
}

/// The house's dashboard, as far as the home check needs it (a fake: the app's
/// HTTP goes here instead of the network). `/api/capabilities` carries
/// `server_version`; `/api/away/status` is a signed v1 document (no DAC2
/// commitment) about the phone's kept keys, signed with the shared TEST
/// identity (`Fixtures/away_enroll_vector.json`'s seed, never a house's).
final class ProofDashboard: URLProtocol, @unchecked Sendable {

    nonisolated(unsafe) static var serverVersion = "1.6.0"
    nonisolated(unsafe) static var enrolment: AwayEnrolment?
    nonisolated(unsafe) static var deviceID = ""

    static let seedHex = "3c0a21af0f600eed7b0752325092282a28139550c8084e1107ca5a450264970f"
    static var key: Curve25519.Signing.PrivateKey {
        try! Curve25519.Signing.PrivateKey(rawRepresentation: Data(stride(from: 0, to: seedHex.count, by: 2).map { UInt8(seedHex[seedHex.index(seedHex.startIndex, offsetBy: $0)..<seedHex.index(seedHex.startIndex, offsetBy: $0 + 2)], radix: 16)! }))
    }
    static var pin: ServerIdentity.Pin {
        let pub = key.publicKey.rawRepresentation
        return ServerIdentity.Pin(publicKey: pub.base64EncodedString(), fingerprint: ServerIdentity.fingerprintOf(pub))
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let url = request.url!
        var status = 200
        var body = Data("{}".utf8)
        switch url.path {
        case "/api/capabilities":
            body = Data(#"{"server_version":"\#(Self.serverVersion)"}"#.utf8)
        case "/api/away/status":
            body = Self.statusBody(challenge: URLComponents(url: url, resolvingAgainstBaseURL: false)?
                .queryItems?.first { $0.name == "challenge" }?.value)
        default:
            status = 404
        }
        let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: "HTTP/1.1",
                                       headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: body)
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}

    private static func statusBody(challenge: String?) -> Data {
        guard let e = enrolment else { return Data("{}".utf8) }
        let noise = AwayKeyCodec.base64url(try! e.noiseKey().publicKey)
        let tor = AwayKeyCodec.base32(try! NoiseKeyPair(privateKey: e.torAuthPrivate).publicKey)
        var doc: [String: Any] = [
            "kind": "away_status", "device_id": deviceID, "noise_pub": noise, "tor_auth_pub": tor,
            "onion": e.onion, "port": e.port, "house_noise_pub": AwayKeyCodec.base64url(e.houseNoisePublic),
            "proto": e.proto, "issued_at": Int(Date().timeIntervalSince1970),
        ]
        if let challenge { doc["challenge"] = challenge }
        let message = AwaySigned.message(context: "domovoi-away-status-v1", doc: doc)!
        let envelope: [String: Any] = [
            "algorithm": "ed25519",
            "public_key": key.publicKey.rawRepresentation.base64EncodedString(),
            "doc": doc,
            "signature": try! key.signature(for: message).base64EncodedString(),
        ]
        let object: [String: Any] = ["house": "on", "enrolled": true, "state": "ready", "signed": envelope]
        return try! JSONSerialization.data(withJSONObject: object)
    }
}
