import CryptoKit
import Foundation
import XCTest
@testable import DomovoiKit

/// Calls, phase C1 (1.6.0): the proof byte for byte against the house's own
/// tests (`domovoi/tests/test_calls.py`), the frames, and the model's rules:
/// never answer by itself, the identity gate before any token, a "no" that
/// ends the ring at once, the lockout said plainly, and the audio socket's
/// proof before any audio.
final class CallsProofTests: XCTestCase {

    // The house's test vector: `_seed("dev-1")` is sha256("ring-dev-1"), and
    // the house signs RFC 8032 Ed25519 (deterministic). Computed with the
    // `cryptography` package from the same seed.
    static let seed = "31CCKkQld23EIZpae_g8LifQV5C-NFoH3Zh_0qVmV2I"
    static let pub = "EMwTDacuXHVGtuuSuVcphNtNjXrh6wU_8sBLLb8-9Ao"
    static let challenge = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"   // bytes 0..31
    static let callID = "ICEiIyQlJicoKSorLC0uLzAxMjM0NTY3ODk6Ozw9Pj8"      // bytes 32..63
    static let fp = "SHA256:test-house-fingerprint"
    static let houseListenSig =
        "CMEJU_WcpNFl4pmq_LRLHv8fULDcydJZOSQ07Daox7IuPlrUPp20SzMW8t_9AoLfyPYKHG2nhpZTVUsxXMe3DQ"
    static let houseAudioSig =
        "1FvKDm9xMyVjKFnQM_E8R4XMePWoU-l_eKXceGj7oWMHQDIAxQ8wAaw8QS-9wK7ub16Y5E19eLmkt-gc6lTvBg"

    static var key: Curve25519.Signing.PrivateKey {
        try! Curve25519.Signing.PrivateKey(rawRepresentation: AwayKeyCodec.unbase64url(seed, size: 32)!)
    }

    /// `test_the_proof_message_is_exact`, the same literal.
    func testTheProofMessageIsTheHousesByteForByte() {
        XCTAssertEqual(
            CallsProof.message(context: "domovoi-calls-listen-v1", subject: "dev-1", challenge: "abc", fingerprint: "SHA256:xyz"),
            Data("domovoi-calls-listen-v1\ndev-1\nabc\nSHA256:xyz".utf8)
        )
        XCTAssertEqual(CallsProof.listenContext, "domovoi-calls-listen-v1")
        XCTAssertEqual(CallsProof.audioContext, "domovoi-calls-audio-v1")
    }

    /// The house's own (deterministic) signatures verify over this phone's
    /// message bytes: the two messages are the same bytes.
    func testTheHousesSignaturesVerifyOverThisPhonesMessages() throws {
        XCTAssertEqual(AwayKeyCodec.base64url(Self.key.publicKey.rawRepresentation), Self.pub)
        let pub = Self.key.publicKey
        let listen = CallsProof.message(context: CallsProof.listenContext, subject: "dev-1",
                                        challenge: Self.challenge, fingerprint: Self.fp)
        let audio = CallsProof.message(context: CallsProof.audioContext, subject: Self.callID,
                                       challenge: Self.challenge, fingerprint: Self.fp)
        XCTAssertTrue(pub.isValidSignature(AwayKeyCodec.unbase64url(Self.houseListenSig, size: 64)!, for: listen))
        XCTAssertTrue(pub.isValidSignature(AwayKeyCodec.unbase64url(Self.houseAudioSig, size: 64)!, for: audio))
        // And not across contexts.
        XCTAssertFalse(pub.isValidSignature(AwayKeyCodec.unbase64url(Self.houseListenSig, size: 64)!, for: audio))
    }

    /// The frame this phone sends: one `sig`, 86 characters, verifying only
    /// over its own context, subject, challenge and pinned fingerprint.
    func testTheSignatureFrameSignsExactlyTheFourLines() throws {
        let frame = try XCTUnwrap(CallsProof.signatureFrame(
            key: Self.key, context: CallsProof.listenContext, subject: "dev-1",
            challenge: Self.challenge, fingerprint: Self.fp))
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(frame.utf8)) as? [String: String])
        XCTAssertEqual(Array(object.keys), ["sig"])
        let sig = try XCTUnwrap(object["sig"])
        XCTAssertEqual(sig.count, 86)
        let raw = try XCTUnwrap(AwayKeyCodec.unbase64url(sig, size: 64))
        let pub = Self.key.publicKey
        func over(_ c: String, _ s: String, _ ch: String, _ f: String) -> Bool {
            pub.isValidSignature(raw, for: CallsProof.message(context: c, subject: s, challenge: ch, fingerprint: f))
        }
        XCTAssertTrue(over(CallsProof.listenContext, "dev-1", Self.challenge, Self.fp))
        XCTAssertFalse(over(CallsProof.audioContext, "dev-1", Self.challenge, Self.fp))
        XCTAssertFalse(over(CallsProof.listenContext, "dev-2", Self.challenge, Self.fp))
        XCTAssertFalse(over(CallsProof.listenContext, "dev-1", Self.callID, Self.fp))
        XCTAssertFalse(over(CallsProof.listenContext, "dev-1", Self.challenge, "SHA256:look-alike-house"))
    }

    /// Nothing that isn't the house's challenge shape is signed, and nothing
    /// that would move the lines.
    func testOnlyAWellFormedChallengeIsSigned() {
        let key = Self.key
        XCTAssertNil(CallsProof.signatureFrame(key: key, context: CallsProof.listenContext, subject: "dev-1",
                                               challenge: "abc", fingerprint: Self.fp))
        XCTAssertNil(CallsProof.signatureFrame(key: key, context: CallsProof.listenContext, subject: "dev-1",
                                               challenge: Self.challenge + "=", fingerprint: Self.fp))
        XCTAssertNil(CallsProof.signatureFrame(key: key, context: CallsProof.listenContext, subject: "dev-1\nx",
                                               challenge: Self.challenge, fingerprint: Self.fp))
        XCTAssertNil(CallsProof.signatureFrame(key: key, context: CallsProof.listenContext, subject: "dev-1",
                                               challenge: Self.challenge, fingerprint: "SHA256:a\nb"))
        XCTAssertNil(CallsProof.signatureFrame(key: key, context: CallsProof.listenContext, subject: "",
                                               challenge: Self.challenge, fingerprint: Self.fp))
    }

    func testTheHousesFramesAreRead() {
        let id = Self.callID
        XCTAssertEqual(CallsFrames.parse(#"{"type":"challenge","challenge":"\#(Self.challenge)"}"#), .challenge(Self.challenge))
        XCTAssertEqual(CallsFrames.parse(#"{"type":"listening","calls":1,"ring_timeout_sec":30}"#), .listening(ringTimeoutSec: 30))
        XCTAssertEqual(
            CallsFrames.parse(#"{"type":"ring","call_id":"\#(id)","from":{"kind":"room","room_id":"kitchen","label":"Kitchen"},"ring_until":"2026-12-08T10:00:30+00:00"}"#),
            .ring(CallsRing(callID: id, from: CallsCaller(kind: "room", roomID: "kitchen", label: "Kitchen"),
                            ringUntil: "2026-12-08T10:00:30+00:00"))
        )
        XCTAssertEqual(CallsFrames.parse(#"{"type":"ring_cancel","call_id":"\#(id)","reason":"answered_elsewhere"}"#),
                       .ringCancel(callID: id, reason: "answered_elsewhere"))
        XCTAssertEqual(
            CallsFrames.parse(#"{"type":"answered","call_id":"\#(id)","audio_path":"/v1/calls/\#(id)/audio","open_within_sec":10}"#),
            .answered(callID: id, audioPath: "/v1/calls/\(id)/audio", openWithinSec: 10)
        )
        XCTAssertEqual(CallsFrames.parse(#"{"type":"error","code":"already_answered","call_id":"\#(id)"}"#),
                       .error(code: "already_answered", callID: id, detail: nil))
        XCTAssertEqual(CallsFrames.parse(#"{"type":"error","code":"too_many_tries"}"#), .error(code: "too_many_tries", callID: nil, detail: nil))
        XCTAssertEqual(CallsFrames.parse(#"{"type":"error","code":"unavailable","detail":"Nope."}"#), .error(code: "unavailable", callID: nil, detail: "Nope."))
        XCTAssertEqual(CallsFrames.parse(#"{"type":"pong"}"#), .pong)
        XCTAssertEqual(CallsFrames.parse(#"{"type":"later"}"#), .other("later"))
        // A ring with a call id that isn't one, a frame over 1 KiB, not JSON.
        XCTAssertNil(CallsFrames.parse(#"{"type":"ring","call_id":"short","from":{"label":"Kitchen"}}"#))
        XCTAssertNil(CallsFrames.parse(#"{"type":"pong","pad":"\#(String(repeating: "x", count: 1100))"}"#))
        XCTAssertNil(CallsFrames.parse("not json"))
    }

    func testThePhonesFramesAreTheContracts() throws {
        func object(_ text: String) throws -> [String: String] {
            try XCTUnwrap(JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: String])
        }
        XCTAssertEqual(try object(CallsFrames.answer("C")), ["type": "answer", "call_id": "C"])
        XCTAssertEqual(try object(CallsFrames.decline("C")), ["type": "decline", "call_id": "C", "reason": "declined"])
        XCTAssertEqual(try object(CallsFrames.decline("C", busy: true)), ["type": "decline", "call_id": "C", "reason": "busy"])
        XCTAssertEqual(try object(CallsFrames.ping), ["type": "ping"])
        XCTAssertEqual(CallsFrames.audioPath("C"), "/v1/calls/C/audio")
    }

    func testTheRingKeyKeepsItsSeedAndRegistrationInTheKeychain() {
        let items = InMemoryKeychain()
        let vault = CallsRingKeyVault(items: items)
        let key = CallsRingKey(seed: AwayKeyCodec.unbase64url(Self.seed, size: 32)!, deviceID: "ios-7f3a", fingerprint: Self.fp)
        XCTAssertTrue(vault.set(key, for: "http://10.0.0.42:6369/"))
        XCTAssertEqual(vault.key(for: "http://10.0.0.42:6369"), key)
        XCTAssertEqual(vault.key(for: "http://10.0.0.42:6369")?.publicKey, Self.pub)
        XCTAssertNil(vault.key(for: "http://10.0.0.99:6369"))
        XCTAssertTrue(vault.set(nil, for: "http://10.0.0.42:6369"))
        XCTAssertNil(vault.key(for: "http://10.0.0.42:6369"))
        // A fresh key is 32 random bytes, its public half 43 characters.
        let fresh = CallsRingKey.make()
        XCTAssertEqual(fresh.seed.count, 32)
        XCTAssertEqual(fresh.publicKey?.count, 43)
        XCTAssertFalse(fresh.registered)
    }

    func testTheCoresSocketAddress() {
        XCTAssertEqual(callsSocketURL(house: "http://10.0.0.42:6369", info: DropInPhoneInfo(domovoiPort: 6370), path: "/v1/calls/listen"),
                       "ws://10.0.0.42:6370/v1/calls/listen")
        XCTAssertEqual(callsSocketURL(house: "https://domovoi.lan", info: DropInPhoneInfo(domovoiHost: "core.lan"), path: "/v1/calls/listen"),
                       "wss://core.lan:6370/v1/calls/listen")
    }

    /// The device key goes on a call socket on the core's port (the house
    /// refuses one without it), and on nothing else there.
    func testTheDeviceKeyGoesToTheCallSocketsOnly() {
        XCTAssertTrue(DeviceKeyRoutes.carries("/v1/calls/listen"))
        XCTAssertTrue(DeviceKeyRoutes.carries("/api/calls/ring-key"))
        XCTAssertFalse(DeviceKeyRoutes.carries("/v1/dropin/kitchen"))
        XCTAssertFalse(DeviceKeyRoutes.carries("/v1/callsx"))
    }
}

@MainActor
final class CallsModelTests: XCTestCase {

    private let server = "http://10.0.0.42:6369"

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
        PlayerMicArbiter.shared.reset()
        HouseholdLock.shared.setRoomModeActive(false)
    }

    override func tearDown() {
        StubURLProtocol.reset()
        PlayerMicArbiter.shared.reset()
        HouseholdLock.shared.setRoomModeActive(false)
        super.tearDown()
    }

    // MARK: - the rig

    private final class Socket: DropInSocket {
        let binary = Shared<[Data]>([])
        let text = Shared<[String]>([])
        let closes = Shared(0)
        func sendBinary(_ data: Data) { binary.mutate { $0.append(data) } }
        func sendText(_ text: String) { self.text.mutate { $0.append(text) } }
        func close() { closes.mutate { $0 += 1 } }
    }

    private final class Transport: DropInSocketTransport {
        let opened = Shared<[URLRequest]>([])
        let events = Shared<[DropInSocketEvents]>([])
        let sockets = Shared<[Socket]>([])
        func open(_ request: URLRequest, reporting events: DropInSocketEvents) -> any DropInSocket {
            let socket = Socket()
            opened.mutate { $0.append(request) }
            self.events.mutate { $0.append(events) }
            sockets.mutate { $0.append(socket) }
            return socket
        }
        var line: Socket? { sockets.current.first }
        var lineEvents: DropInSocketEvents? { events.current.first }
    }

    private final class Ringer: CallsRinger {
        var rings: [CallsRing] = []
        var stops: [CallsRingStop] = []
        var connected = 0
        var ended = 0
        var missed: [CallsRing] = []
        var shows = true
        func ring(_ ring: CallsRing, id: UUID) async -> Bool { rings.append(ring); return shows }
        func ringStopped(id: UUID, reason: CallsRingStop) { stops.append(reason) }
        func callConnected(id: UUID) { connected += 1 }
        func callEnded(id: UUID) { ended += 1 }
        func missed(_ ring: CallsRing) { missed.append(ring) }
    }

    private final class House: Sendable {
        let identity = Shared(TestIdentity.real)
        let ringKeyAnswer = Shared((200, #"{"ok":true,"device_id":"ios-7f3a","claimed":true,"fingerprint":"FP"}"#))
        let asked = Shared<[String]>([])

        func install() {
            StubURLProtocol.dispatch { [self] request in
                guard let url = request.url,
                      let parts = URLComponents(url: url, resolvingAgainstBaseURL: false)
                else { return .json("{}", status: 404) }
                asked.mutate { $0.append("\(request.httpMethod ?? "GET") \(parts.path)") }
                if parts.path == "/api/health" {
                    let challenge = (parts.queryItems ?? []).first { $0.name == "challenge" }?.value
                    return .json((try? identity.current.healthBody(challenge: challenge)) ?? "{}")
                }
                if parts.path.hasSuffix("/dropin/phone-info") {
                    return .json(#"{"room_id":"calls","domovoi_host":null,"domovoi_port":6370,"ws_path":"/v1/dropin/calls","audio_sample_rate":16000}"#)
                }
                if parts.path == "/api/calls/ring-key" {
                    if request.httpMethod == "DELETE" { return .json(#"{"ok":true,"dropped":true}"#) }
                    let (status, body) = ringKeyAnswer.current
                    return .json(body.replacingOccurrences(of: "FP", with: TestIdentity.real.pin.fingerprint), status: status)
                }
                return .json("{}")
            }
        }
    }

    private struct Rig {
        let model: CallsModel
        let house: House
        let transport: Transport
        let ringer: Ringer
        let audio: RecordingDropInAudio
        let vault: CallsRingKeyVault
        let client: DomovoiClient
    }

    private func rig(registered: Bool = true, micAllowed: Bool = true, busyElsewhere: Bool = false) -> Rig {
        let house = House()
        house.install()
        let store = InMemoryShellStore(serverURL: server, token: "household-abc")
        store.trustServer(server, identity: TestIdentity.real.pin)
        let keys = DeviceKeyStore()
        keys.rememberDeviceKey("dk-mine-CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC", for: server)
        let container = AppContainer(
            store: store,
            vault: TokenVault(items: InMemoryKeychain()),
            lock: HouseholdLock.shared,
            clock: { 0 },
            configuration: StubURLProtocol.session(timeout: 1),
            deviceKeys: keys
        )
        let vault = CallsRingKeyVault(items: InMemoryKeychain())
        if registered {
            vault.set(CallsRingKey(seed: AwayKeyCodec.unbase64url(CallsProofTests.seed, size: 32)!,
                                   deviceID: "ios-7f3a", fingerprint: TestIdentity.real.pin.fingerprint), for: server)
        }
        let transport = Transport()
        let ringer = Ringer()
        let audio = RecordingDropInAudio()
        let deps = CallsDeps(
            client: container.client,
            vault: vault,
            pinnedFingerprint: CallsDeps.pinnedFingerprint(gate: container.identity, pins: store),
            transport: transport,
            audio: audio,
            session: RecordingPlayerAudioSession(),
            permission: FixedMicPermission(micAllowed),
            busyElsewhere: { busyElsewhere },
            sleep: { _ in try await Task.sleep(for: .seconds(3_600)) }
        )
        let model = CallsModel(deps: deps, ringer: ringer)
        return Rig(model: model, house: house, transport: transport, ringer: ringer, audio: audio, vault: vault, client: container.client)
    }

    private func settle(_ done: @MainActor () -> Bool, _ what: String, file: StaticString = #filePath, line: UInt = #line) async {
        await settleOnWall(done, what, file: file, line: line)
    }

    private func house(_ rig: Rig, _ frame: String, socket: Int = 0) {
        rig.transport.events.current[socket].text(frame)
    }

    private var challenge: String { CallsProofTests.challenge }
    private var callID: String { CallsProofTests.callID }

    /// Open the line and prove it: the state most cases start from.
    private func listening(_ rig: Rig) async {
        await rig.model.connect()
        await settle({ rig.transport.opened.current.count == 1 }, "the line opened")
        house(rig, #"{"type":"challenge","challenge":"\#(challenge)"}"#)
        await settle({ rig.transport.line?.text.current.count == 1 }, "the proof was sent")
        house(rig, #"{"type":"listening","calls":1,"ring_timeout_sec":30}"#)
        await settle({ rig.model.line == .listening }, "the line is listening")
    }

    private func ring(_ rig: Rig) async {
        house(rig, #"{"type":"ring","call_id":"\#(callID)","from":{"kind":"room","room_id":"kitchen","label":"Kitchen"},"ring_until":"x"}"#)
        await settle({ rig.model.call?.phase == .ringing && rig.ringer.rings.count == 1 }, "it rang")
    }

    private func sent(_ socket: Socket?) -> [[String: String]] {
        (socket?.text.current ?? []).compactMap {
            try? JSONSerialization.jsonObject(with: Data($0.utf8)) as? [String: String]
        }
    }

    // MARK: - the line

    /// The house proved the pinned identity, then the upgrade carried the
    /// token and the device key to the core's port, and the proof is signed
    /// over the PINNED fingerprint and the device id the house registered.
    func testTheLineIsGatedThenProvedWithThePinnedFingerprint() async throws {
        let rig = rig()
        await listening(rig)
        let request = try XCTUnwrap(rig.transport.opened.current.first)
        XCTAssertEqual(request.url?.absoluteString, "ws://10.0.0.42:6370/v1/calls/listen")
        XCTAssertEqual(request.value(forHTTPHeaderField: deviceTokenHeader), "household-abc")
        XCTAssertEqual(request.value(forHTTPHeaderField: deviceKeyHeader), "dk-mine-CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC")
        let asked = rig.house.asked.current
        XCTAssertEqual(asked.first, "GET /api/health", "the identity probe goes first, before any token")
        let sig = try XCTUnwrap(sent(rig.transport.line).first?["sig"])
        let raw = try XCTUnwrap(AwayKeyCodec.unbase64url(sig, size: 64))
        XCTAssertTrue(CallsProofTests.key.publicKey.isValidSignature(raw, for: CallsProof.message(
            context: CallsProof.listenContext, subject: "ios-7f3a", challenge: challenge,
            fingerprint: TestIdentity.real.pin.fingerprint)))
        XCTAssertEqual(rig.model.line.sentence, CallsStrings.listening)
    }

    /// A house that proves a different key gets no line, no token.
    func testAHouseThatDoesNotProveThePinGetsNoLine() async {
        let rig = rig()
        rig.house.identity.set(TestIdentity.rogue)
        await rig.model.connect()
        XCTAssertTrue(rig.transport.opened.current.isEmpty, "a socket opened to an unproven house")
        XCTAssertEqual(rig.model.line, .notNow(CallsStrings.notProven))
        XCTAssertFalse(rig.house.asked.current.contains { $0.contains("phone-info") }, "a token-bearing read went first")
    }

    func testNoRingKeyNoLine() async {
        let rig = rig(registered: false)
        await rig.model.connect()
        XCTAssertTrue(rig.transport.opened.current.isEmpty)
        XCTAssertEqual(rig.model.line, .off)
    }

    /// `4401 too_many_tries`: said plainly, and not tried again at once.
    func testALockoutIsSaidPlainlyAndNotRetried() async {
        let rig = rig()
        await rig.model.connect()
        await settle({ rig.transport.opened.current.count == 1 }, "the line opened")
        rig.transport.lineEvents?.closedWith?(CallsClose.proof, CallsClose.lockedReason)
        await settle({ rig.model.line == .stopped(CallsStrings.lockedOut) }, "the lockout was said")
        XCTAssertEqual(rig.transport.opened.current.count, 1)
        // Coming back to the app doesn't knock again during the lockout.
        rig.model.appBecameActive()
        for _ in 0..<200 { await Task.yield() }
        XCTAssertEqual(rig.transport.opened.current.count, 1)
    }

    /// The refusal frame before a challenge says the same.
    func testATooManyTriesFrameIsTheLockout() async {
        let rig = rig()
        await rig.model.connect()
        await settle({ rig.transport.opened.current.count == 1 }, "the line opened")
        house(rig, #"{"type":"error","code":"too_many_tries"}"#)
        await settle({ rig.model.line == .stopped(CallsStrings.lockedOut) }, "the lockout was said")
        XCTAssertGreaterThan(rig.transport.line?.closes.current ?? 0, 0)
    }

    /// `4401 ring_key_proof`: the same key is never tried again; a fresh one
    /// is registered once (here the house refuses it: away from home).
    func testARefusedProofIsNotRetriedWithTheSameKey() async {
        let rig = rig()
        rig.house.ringKeyAnswer.set((403, #"{"detail":"calls are set up on the home network only","code":"lan_only"}"#))
        await rig.model.connect()
        await settle({ rig.transport.opened.current.count == 1 }, "the line opened")
        rig.transport.lineEvents?.closedWith?(CallsClose.proof, CallsClose.proofReason)
        await settle({ rig.model.setupLine == CallsStrings.setUpAtHome }, "a fresh key was tried once")
        XCTAssertEqual(rig.model.line, .stopped(CallsStrings.keyRefused))
        XCTAssertEqual(rig.transport.opened.current.count, 1, "the refused key knocked again")
    }

    /// A room-mode phone closes its line and opens none.
    func testRoomModeClosesTheLine() async {
        let rig = rig()
        await listening(rig)
        HouseholdLock.shared.setRoomModeActive(true)
        rig.model.roomModeChanged(active: true)
        XCTAssertEqual(rig.transport.line?.closes.current, 1)
        XCTAssertEqual(rig.model.line, .notNow(CallsStrings.roomMode))
        await rig.model.connect()
        XCTAssertEqual(rig.transport.opened.current.count, 1)
    }

    /// The device key goes to the core's port for the call sockets only:
    /// never on the drop-in socket there, never to another host.
    func testTheDeviceKeyCrossesToTheCorePortForCallsOnly() async {
        let rig = rig()
        await listening(rig)   // the gate has a verdict now
        let client = rig.client
        let dropIn = client.webSocketUpgrade("ws://10.0.0.42:6370/v1/dropin/kitchen")?.mint()
        XCTAssertEqual(dropIn?.value(forHTTPHeaderField: deviceTokenHeader), "household-abc")
        XCTAssertNil(dropIn?.value(forHTTPHeaderField: deviceKeyHeader))
        let elsewhere = client.webSocketUpgrade("ws://10.0.0.43:6370/v1/calls/listen")?.mint()
        XCTAssertNil(elsewhere?.value(forHTTPHeaderField: deviceKeyHeader))
        XCTAssertNil(elsewhere?.value(forHTTPHeaderField: deviceTokenHeader))
        let calls = client.webSocketUpgrade("ws://10.0.0.42:6370/v1/calls/listen")?.mint()
        XCTAssertNotNil(calls?.value(forHTTPHeaderField: deviceKeyHeader))
    }

    /// The app's background time ran out: the line goes, and a ring it
    /// carried can't be answered any more.
    func testTheLineClosesWhenTheAppStopsRunning() async {
        let rig = rig()
        await listening(rig)
        await ring(rig)
        rig.model.appStoppedRunning()
        XCTAssertEqual(rig.model.line, .notNow(CallsStrings.appClosed))
        XCTAssertEqual(rig.transport.line?.closes.current, 1)
        XCTAssertEqual(rig.model.call?.isOver, true)
        XCTAssertEqual(rig.ringer.stops, [.failed])
        // Coming back opens a new line.
        rig.model.appBecameActive()
        await settle({ rig.transport.opened.current.count == 2 }, "the line opened again")
    }

    /// A dropped line (not a proof failure) is tried again, never at once.
    func testADroppedLineIsTriedAgainLater() async {
        let rig = rig()
        await listening(rig)
        rig.transport.lineEvents?.closedWith?(1006, nil)
        await settle({ rig.model.line == .notNow(CallsStrings.connecting) }, "the line went down")
        for _ in 0..<200 { await Task.yield() }
        XCTAssertEqual(rig.transport.opened.current.count, 1, "reconnected without waiting")
    }

    func testAnUnclaimedPhoneIsToldSo() async {
        let rig = rig()
        await rig.model.connect()
        await settle({ rig.transport.opened.current.count == 1 }, "the line opened")
        house(rig, #"{"type":"error","code":"not_claimed"}"#)
        await settle({ rig.model.line == .stopped(CallsStrings.refusal("not_claimed")) }, "the refusal was said")
        rig.transport.lineEvents?.closedWith?(1008, nil)
        for _ in 0..<200 { await Task.yield() }
        XCTAssertEqual(rig.model.line, .stopped(CallsStrings.refusal("not_claimed")))
    }

    // MARK: - ringing

    /// A ring is shown and NEVER answered by itself: no `answer` frame goes
    /// until a person presses Answer.
    func testARingIsNeverAnsweredByItself() async {
        let rig = rig()
        await listening(rig)
        await ring(rig)
        for _ in 0..<500 { await Task.yield() }
        XCTAssertFalse(sent(rig.transport.line).contains { $0["type"] == "answer" }, "the phone answered by itself")
        XCTAssertEqual(rig.ringer.rings.first?.from.label, "Kitchen")
        await rig.model.answer()
        XCTAssertEqual(sent(rig.transport.line).last, ["type": "answer", "call_id": callID])
    }

    /// "No" ends the ring here at once, and the house is told.
    func testDecliningEndsTheRingAtOnce() async {
        let rig = rig()
        await listening(rig)
        await ring(rig)
        rig.model.decline()
        XCTAssertEqual(sent(rig.transport.line).last, ["type": "decline", "call_id": callID, "reason": "declined"])
        XCTAssertEqual(rig.model.call?.isOver, true)
        XCTAssertEqual(rig.ringer.stops, [.declinedHere])
    }

    func testAnsweredElsewhereStopsTheRingWithoutAMissedCall() async {
        let rig = rig()
        await listening(rig)
        await ring(rig)
        house(rig, #"{"type":"ring_cancel","call_id":"\#(callID)","reason":"answered_elsewhere"}"#)
        await settle({ rig.model.call?.isOver == true }, "the ring stopped")
        XCTAssertEqual(rig.model.call?.phase, .ended(CallsStrings.answeredElsewhere))
        XCTAssertEqual(rig.ringer.stops, [.answeredElsewhere])
        XCTAssertTrue(rig.ringer.missed.isEmpty)
    }

    func testACallerWhoGivesUpLeavesAMissedCall() async {
        let rig = rig()
        await listening(rig)
        await ring(rig)
        house(rig, #"{"type":"ring_cancel","call_id":"\#(callID)","reason":"timeout"}"#)
        await settle({ rig.model.call?.isOver == true }, "the ring stopped")
        XCTAssertEqual(rig.ringer.missed.map(\.callID), [callID])
    }

    /// Already on a call (here: the phone network's): `decline busy`, no ring.
    func testABusyPhoneSaysBusy() async {
        let rig = rig(busyElsewhere: true)
        await listening(rig)
        house(rig, #"{"type":"ring","call_id":"\#(callID)","from":{"kind":"room","room_id":"kitchen","label":"Kitchen"}}"#)
        await settle({ sent(rig.transport.line).last?["reason"] == "busy" }, "busy was said")
        XCTAssertNil(rig.model.call)
        XCTAssertTrue(rig.ringer.rings.isEmpty)
    }

    /// A refused microphone answers nothing: the call is declined.
    func testARefusedMicrophoneDeclines() async {
        let rig = rig(micAllowed: false)
        await listening(rig)
        await ring(rig)
        await rig.model.answer()
        XCTAssertFalse(sent(rig.transport.line).contains { $0["type"] == "answer" })
        XCTAssertEqual(sent(rig.transport.line).last?["type"], "decline")
        XCTAssertEqual(rig.model.call?.phase, .ended(CallsStrings.micRefused))
    }

    // MARK: - the answered call

    /// `answered` opens the audio socket at the path this phone builds, with
    /// the same headers; the proof is signed with the audio context over the
    /// call id; no microphone audio goes up before `dropin_start`.
    func testTheAudioSocketIsProvedBeforeAnyAudio() async throws {
        let rig = rig()
        await listening(rig)
        await ring(rig)
        await rig.model.answer()
        house(rig, #"{"type":"answered","call_id":"\#(callID)","audio_path":"/v1/calls/\#(callID)/audio","open_within_sec":10}"#)
        await settle({ rig.transport.opened.current.count == 2 }, "the audio socket opened")
        let request = rig.transport.opened.current[1]
        XCTAssertEqual(request.url?.absoluteString, "ws://10.0.0.42:6370/v1/calls/\(callID)/audio")
        XCTAssertEqual(request.value(forHTTPHeaderField: deviceTokenHeader), "household-abc")
        XCTAssertNotNil(request.value(forHTTPHeaderField: deviceKeyHeader))
        let audioSocket = try XCTUnwrap(rig.transport.sockets.current.last)

        rig.audio.feed(Data(count: DropInAudioFormat.frameBytes))
        XCTAssertTrue(audioSocket.binary.current.isEmpty, "audio went up before the proof")

        house(rig, #"{"type":"challenge","challenge":"\#(challenge)"}"#, socket: 1)
        await settle({ audioSocket.text.current.count == 1 }, "the audio proof was sent")
        let sig = try XCTUnwrap(sent(audioSocket).first?["sig"])
        XCTAssertTrue(CallsProofTests.key.publicKey.isValidSignature(
            try XCTUnwrap(AwayKeyCodec.unbase64url(sig, size: 64)),
            for: CallsProof.message(context: CallsProof.audioContext, subject: callID, challenge: challenge,
                                    fingerprint: TestIdentity.real.pin.fingerprint)))
        rig.audio.feed(Data(count: DropInAudioFormat.frameBytes))
        XCTAssertTrue(audioSocket.binary.current.isEmpty, "audio went up before the call started")

        house(rig, #"{"type":"dropin_start","peer_room":"kitchen","peer_label":"Kitchen","audio_sample_rate":16000,"full_duplex":true}"#, socket: 1)
        await settle({ rig.model.call?.phase == .live }, "the call went live")
        rig.audio.feed(Data(count: DropInAudioFormat.frameBytes))
        XCTAssertEqual(audioSocket.binary.current.count, 1)
        rig.transport.events.current[1].binary(Data(count: 640))
        XCTAssertEqual(rig.audio.played.count, 1)
        XCTAssertEqual(rig.ringer.connected, 1)

        rig.model.hangUp()
        XCTAssertEqual(audioSocket.text.current.last, DropInFrame.endFrame)
        XCTAssertEqual(rig.model.call?.phase, .ended(CallsStrings.ended))
        XCTAssertFalse(rig.audio.open)
        XCTAssertEqual(rig.ringer.ended, 1)
    }

    /// An `audio_path` that isn't this call's opens nothing.
    func testAForeignAudioPathOpensNothing() async {
        let rig = rig()
        await listening(rig)
        await ring(rig)
        await rig.model.answer()
        house(rig, #"{"type":"answered","call_id":"\#(callID)","audio_path":"/v1/dropin/kitchen"}"#)
        await settle({ rig.model.call?.isOver == true }, "the call ended")
        XCTAssertEqual(rig.transport.opened.current.count, 1)
        XCTAssertEqual(rig.model.call?.phase, .ended(CallsStrings.couldntOpen))
    }

    func testTheRoomHangingUpFirstIsSaid() async {
        let rig = rig()
        await listening(rig)
        await ring(rig)
        await rig.model.answer()
        house(rig, #"{"type":"answered","call_id":"\#(callID)","audio_path":"/v1/calls/\#(callID)/audio"}"#)
        await settle({ rig.transport.opened.current.count == 2 }, "the audio socket opened")
        house(rig, #"{"type":"error","code":"call_gone"}"#, socket: 1)
        await settle({ rig.model.call?.isOver == true }, "the call ended")
        XCTAssertEqual(rig.model.call?.phase, .ended(CallsStrings.roomHungUp))
    }

    /// An answered call's audio socket says why in the house's own words when
    /// it sent a plain sentence (Android: the same `houseRefusalSentence`);
    /// otherwise the answer-lost words stay.
    func testTheAudioSocketsErrorFrameShowsAPlainSentenceElseTheAnswerLostWords() async {
        let long = String(repeating: "a", count: 201)
        let cases: [(String, String)] = [
            (#"{"type":"error","code":"unavailable","detail":"The room can't take the call right now."}"#,
             "The room can't take the call right now."),
            (#"{"type":"error","code":"call_gone","detail":"The room hung up."}"#, "The room hung up."),
            (#"{"type":"error","code":"unavailable","detail":"\#(long)"}"#, CallsStrings.couldntOpen),
            (#"{"type":"error","code":"unavailable","detail":"KeyError: 'x'"}"#, CallsStrings.couldntOpen),
            (#"{"type":"error","code":"call_gone","detail":"  "}"#, CallsStrings.roomHungUp),
            (#"{"type":"error","code":"unavailable"}"#, CallsStrings.couldntOpen),
        ]
        for (frame, said) in cases {
            let rig = rig()
            await listening(rig)
            await ring(rig)
            await rig.model.answer()
            house(rig, #"{"type":"answered","call_id":"\#(callID)","audio_path":"/v1/calls/\#(callID)/audio"}"#)
            await settle({ rig.transport.opened.current.count == 2 }, "the audio socket opened")
            house(rig, frame, socket: 1)
            await settle({ rig.model.call?.isOver == true }, "the call ended")
            XCTAssertEqual(rig.model.call?.phase, .ended(said), frame)
        }
    }

    /// A call a person answered when the room's microphone is muted: the
    /// audio socket's `error` carries the house's words, else the muted
    /// room's own; `dropin_end` with reason `target_muted` says it ended.
    func testAMutedRoomOnTheAudioSocketSaysSo() async {
        for (frame, said) in [
            (#"{"type":"error","code":"target_muted","detail":"That room's microphone is muted."}"#, "That room's microphone is muted."),
            (#"{"type":"error","code":"target_muted"}"#, "That room's microphone is muted."),
            (#"{"type":"dropin_end","reason":"target_muted"}"#, "That room's microphone was muted, so the call ended."),
        ] {
            let rig = rig()
            await listening(rig)
            await ring(rig)
            await rig.model.answer()
            house(rig, #"{"type":"answered","call_id":"\#(callID)","audio_path":"/v1/calls/\#(callID)/audio"}"#)
            await settle({ rig.transport.opened.current.count == 2 }, "the audio socket opened")
            house(rig, frame, socket: 1)
            await settle({ rig.model.call?.isOver == true }, "the call ended")
            XCTAssertEqual(rig.model.call?.phase, .ended(said), frame)
        }
    }

    /// `peer_mic` (room muted during a call a person answered): parsed, shown
    /// as a line, the call stays up, an unmute clears it; a bad `muted` is
    /// ignored.
    func testPeerMicShowsALineAndTheCallStaysUp() async {
        XCTAssertEqual(CallsFrames.parse(#"{"type":"peer_mic","muted":true,"detail":"The kitchen muted its microphone."}"#),
                       .peerMic(muted: true, detail: "The kitchen muted its microphone."))
        XCTAssertEqual(CallsFrames.parse(#"{"type":"peer_mic","muted":false,"detail":""}"#), .peerMic(muted: false, detail: ""))
        XCTAssertNil(CallsFrames.parse(#"{"type":"peer_mic","muted":1}"#))
        XCTAssertNil(CallsFrames.parse(#"{"type":"peer_mic"}"#))

        let rig = rig()
        await listening(rig)
        await ring(rig)
        await rig.model.answer()
        house(rig, #"{"type":"answered","call_id":"\#(callID)","audio_path":"/v1/calls/\#(callID)/audio"}"#)
        await settle({ rig.transport.opened.current.count == 2 }, "the audio socket opened")
        let audioSocket = rig.transport.sockets.current.last
        house(rig, #"{"type":"challenge","challenge":"\#(challenge)"}"#, socket: 1)
        await settle({ audioSocket?.text.current.count == 1 }, "the audio proof was sent")
        house(rig, #"{"type":"dropin_start","peer_room":"kitchen","peer_label":"Kitchen","audio_sample_rate":16000,"full_duplex":true}"#, socket: 1)
        await settle({ rig.model.call?.phase == .live }, "the call went live")
        XCTAssertNil(rig.model.peerMicNote)
        house(rig, #"{"type":"peer_mic","muted":true,"detail":"The kitchen muted its microphone."}"#, socket: 1)
        await settle({ rig.model.peerMicNote == "The kitchen muted its microphone." }, "the line")
        XCTAssertEqual(rig.model.call?.phase, .live)
        house(rig, #"{"type":"peer_mic","muted":true,"detail":""}"#, socket: 1)
        await settle({ rig.model.peerMicNote == "The room muted its microphone." }, "the fallback line")
        house(rig, #"{"type":"peer_mic","muted":false,"detail":""}"#, socket: 1)
        await settle({ rig.model.peerMicNote == nil }, "an unmute clears it")
        XCTAssertEqual(rig.model.call?.phase, .live)
    }

    // MARK: - turning it on

    /// On: the house proves itself first, the key is registered, and kept
    /// only when the answer's fingerprint is the pinned one.
    func testTurningOnRegistersAndKeepsTheKey() async throws {
        let rig = rig(registered: false)
        await rig.model.turnOn()
        let key = try XCTUnwrap(rig.vault.key(for: server))
        XCTAssertEqual(key.deviceID, "ios-7f3a")
        XCTAssertEqual(key.fingerprint, TestIdentity.real.pin.fingerprint)
        XCTAssertTrue(rig.model.ringsHere)
        let asked = rig.house.asked.current
        let probe = try XCTUnwrap(asked.firstIndex(of: "GET /api/health"))
        let post = try XCTUnwrap(asked.firstIndex(of: "POST /api/calls/ring-key"))
        XCTAssertLessThan(probe, post)
        XCTAssertEqual(rig.transport.opened.current.count, 1, "the line opens once it is on")
    }

    func testAnAnswerWithAnotherFingerprintKeepsNothing() async {
        let rig = rig(registered: false)
        rig.house.ringKeyAnswer.set((200, #"{"ok":true,"device_id":"ios-7f3a","claimed":true,"fingerprint":"SHA256:look-alike"}"#))
        await rig.model.turnOn()
        XCTAssertNil(rig.vault.key(for: server))
        XCTAssertEqual(rig.model.setupLine, CallsStrings.fingerprintDiffers)
        XCTAssertTrue(rig.transport.opened.current.isEmpty)
    }

    /// Android `RingKeyRefusalTest`: a refused ring key is a sentence, never
    /// the house's code. Same words as `CallsText.BAD_KEY` / `RING_KEY_REFUSED`.
    func testARefusedRingKeyIsASentenceNotACode() async {
        XCTAssertEqual(
            CallsStrings.badKey,
            "The house couldn’t use this phone’s ring key. Turn “Ring this phone at home” on again to make a new one.")
        XCTAssertEqual(
            CallsStrings.ringKeyRefused,
            "The house couldn’t set up calls for this phone. Try again at home, and update Domovoi on both if it keeps happening.")
        for (code, want) in [("bad_key", CallsStrings.badKey), ("something_new", CallsStrings.ringKeyRefused)] {
            let rig = rig(registered: false)
            rig.house.ringKeyAnswer.set((400, #"{"code":"\#(code)"}"#))
            await rig.model.turnOn()
            XCTAssertEqual(rig.model.setupLine, want, code)
            XCTAssertFalse(rig.model.setupLine?.contains(code) ?? true, code)
            XCTAssertNil(rig.vault.key(for: server))
        }
    }

    func testTurningOffForgetsTheKey() async {
        let rig = rig()
        await listening(rig)
        await rig.model.turnOff()
        XCTAssertNil(rig.vault.key(for: server))
        XCTAssertEqual(rig.model.line, .off)
        XCTAssertTrue(rig.house.asked.current.contains("DELETE /api/calls/ring-key"))
    }
}
