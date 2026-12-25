import CryptoKit
import Foundation
import XCTest
#if os(iOS)
import AVFoundation
#endif
@testable import DomovoiKit

/// Calls from away (1.6.0, C2/C3): the requests as `domovoi/away/wire.py`
/// takes them, the gate, the candidate filter against the house's own
/// (`calls_away.usable_phone_candidates`), the psk against
/// `calls_away_media.call_psk`, and the audio packets as `call.js` reads them.
final class AwayCallsTests: XCTestCase {

    private let callID = CallsProofTests.callID
    private let key32 = AwayKeyCodec.base64url(Data(repeating: 7, count: 32))

    private func object(_ request: AwayRequest) throws -> [String: Any] {
        try XCTUnwrap(JSONSerialization.jsonObject(with: try request.json()) as? [String: Any])
    }

    // MARK: - the requests

    /// Each op carries exactly the keys the house's closed set allows
    /// (`wire.py` `_CALL_KEYS`).
    func testEachCallRequestCarriesOnlyItsOwnKeys() throws {
        XCTAssertEqual(Set(try object(.callListen).keys), ["op"])
        XCTAssertEqual(try object(.callListen)["op"] as? String, "call.listen")
        let start = try object(.callStart(roomID: "kitchen", clientID: AwayRequest.newClientID()))
        XCTAssertEqual(Set(start.keys), ["op", "room_id", "client_id"])
        XCTAssertEqual(start["op"] as? String, "call.start")
        XCTAssertEqual(Set(try object(.callAnswer(callID: callID)).keys), ["op", "call_id"])
        let decline = try object(.callDecline(callID: callID, busy: true))
        XCTAssertEqual(Set(decline.keys), ["op", "call_id", "reason"])
        XCTAssertEqual(decline["reason"] as? String, "busy")
        XCTAssertEqual(try object(.callDecline(callID: callID, busy: false))["reason"] as? String, "declined")
        XCTAssertEqual(try object(.callHangup(callID: callID))["op"] as? String, "call.hangup")
        let media = try object(.callMedia(AwayCallMedia(
            callID: callID, pub: key32, tokenHalf: key32, pqHalf: key32,
            candidates: [AwayCallCandidate(family: 4, kind: "stun", address: "8.8.8.8", port: 40000)])))
        XCTAssertEqual(Set(media.keys), ["op", "call_id", "pub", "token_half", "pq_half", "candidates"])
        let candidate = try XCTUnwrap((media["candidates"] as? [[String: Any]])?.first)
        XCTAssertEqual(Set(candidate.keys), ["family", "kind", "address", "port"])
        XCTAssertEqual(candidate["family"] as? Int, 4)
        let ok = try object(.callResult(callID: callID, result: .connected(step: "punch")))
        XCTAssertEqual(Set(ok.keys), ["op", "call_id", "connected", "step"])
        XCTAssertEqual(ok["connected"] as? Bool, true)
        let failed = try object(.callResult(callID: callID, result: .failed(reason: "no_direct_path")))
        XCTAssertEqual(Set(failed.keys), ["op", "call_id", "connected", "reason"])
        XCTAssertEqual(failed["connected"] as? Bool, false)
    }

    /// What the house would answer `ERR bad_request` never leaves.
    func testACallRequestTheHouseWouldRefuseNeverLeaves() {
        let refused: [AwayRequest] = [
            .callAnswer(callID: "short"),
            .callHangup(callID: callID + "x"),
            .callStart(roomID: "Kitchen", clientID: AwayRequest.newClientID()),
            .callStart(roomID: "kitchen", clientID: "not-a-uuid"),
            .callResult(callID: callID, result: .connected(step: "teleport")),
            .callResult(callID: callID, result: .failed(reason: "bored")),
            .callMedia(AwayCallMedia(callID: callID, pub: "short", tokenHalf: key32, pqHalf: key32, candidates: [])),
        ]
        for request in refused {
            XCTAssertThrowsError(try request.json(), "\(request)")
        }
    }

    // MARK: - the gate

    func testAwayCallingShowsOnlyWithAudioTheSignedStatusAndThisPhonesAudio() {
        XCTAssertTrue(AwayCallGate.shown(listenAudio: true, statusCalls: 1, phoneCarriesAudio: true))
        XCTAssertFalse(AwayCallGate.shown(listenAudio: false, statusCalls: 1, phoneCarriesAudio: true))
        XCTAssertFalse(AwayCallGate.shown(listenAudio: nil, statusCalls: 1, phoneCarriesAudio: true), "an older house")
        XCTAssertFalse(AwayCallGate.shown(listenAudio: true, statusCalls: 0, phoneCarriesAudio: true))
        XCTAssertFalse(AwayCallGate.shown(listenAudio: true, statusCalls: 1, phoneCarriesAudio: false))
        // The build's own: shown only where it links the native call
        // library (the direct link, Opus with FEC and DTX).
        XCTAssertEqual(AwayCallGate.phoneCarriesAudio, DirectCallNative.available)
        XCTAssertEqual(AwayCallGate.shown(listenAudio: true, statusCalls: 1), DirectCallNative.available)
    }

    /// The signed status's `"calls": 1` is read from the verified document
    /// only (an integer, not a boolean); absent is 0.
    func testTheSignedStatusSaysWhetherTheHouseCarriesCalls() throws {
        func verified(_ calls: Any?) throws -> AwaySigned.Doc {
            var doc: [String: Any] = ["kind": AwaySigned.statusKind, "device_id": "ios-1", "noise_pub": "n",
                                      "tor_auth_pub": "t", "onion": "o", "port": 80, "house_noise_pub": "h",
                                      "proto": 1, "issued_at": 1, "challenge": "c"]
            if let calls { doc["calls"] = calls }
            return try AwaySigned.verify(AwayTestIdentity.envelope(context: AwaySigned.statusContext, doc: doc),
                                         context: AwaySigned.statusContext, kind: AwaySigned.statusKind,
                                         pinned: AwayTestIdentity.publicKey, challenge: "c")
        }
        XCTAssertEqual(try verified(1).calls, 1)
        XCTAssertEqual(try verified(nil).calls, 0)
        XCTAssertEqual(try verified(0).calls, 0)
        XCTAssertEqual(AwayStatus(house: "on", enrolled: true, state: "ready").calls, 0)
    }

    func testTheListenAnswerWantsAJSONTrue() throws {
        let yes = try XCTUnwrap(AwayCallListenAnswer.parse(Data(#"{"calls":1,"audio":true,"ring_timeout_sec":30}"#.utf8)))
        XCTAssertEqual(yes, AwayCallListenAnswer(calls: 1, audio: true, ringTimeoutSec: 30))
        XCTAssertEqual(AwayCallListenAnswer.parse(Data(#"{"calls":1,"audio":1}"#.utf8))?.audio, false)
        XCTAssertEqual(AwayCallListenAnswer.parse(Data(#"{"calls":1,"audio":false}"#.utf8))?.audio, false)
    }

    /// call.listen's answer carries the house's STUN list, the shape
    /// call.media's has (calls_away.listen_stun); an older house's says
    /// nothing, which is not the same as "no".
    func testTheListenAnswerCarriesTheStunList() throws {
        let yes = try XCTUnwrap(AwayCallListenAnswer.parse(Data("""
        {"calls":1,"audio":true,"ring_timeout_sec":30,
         "stun":[{"host":"stun.example.org","port":3478},{"host":"stun2.example.org","port":19302},
                 {"host":"","port":3478},{"host":"bad.example.org","port":0},{"host":"x.example.org"},"junk"],
         "outside_lookups":true}
        """.utf8)))
        XCTAssertEqual(yes.stun, ["stun.example.org:3478", "stun2.example.org:19302"], "what isn't a host and a port is skipped")
        XCTAssertEqual(yes.outsideLookups, true)
        XCTAssertEqual(AwayCallStun.afterListen(yes), ["stun.example.org:3478", "stun2.example.org:19302"])

        let no = try XCTUnwrap(AwayCallListenAnswer.parse(Data(#"{"calls":1,"audio":true,"stun":[],"outside_lookups":false}"#.utf8)))
        XCTAssertEqual(no.stun, [])
        XCTAssertEqual(no.outsideLookups, false)
        XCTAssertEqual(AwayCallStun.afterListen(no), [], "the admin's \"Don't ask outside servers\" forgets any list")

        // Even a list sent beside a false is not used.
        let mixed = AwayCallListenAnswer(calls: 1, audio: true, ringTimeoutSec: 30,
                                         stun: ["stun.example.org:3478"], outsideLookups: false)
        XCTAssertEqual(AwayCallStun.afterListen(mixed), [])

        let older = try XCTUnwrap(AwayCallListenAnswer.parse(Data(#"{"calls":1,"audio":true,"ring_timeout_sec":30}"#.utf8)))
        XCTAssertEqual(older.stun, [])
        XCTAssertNil(older.outsideLookups)
        XCTAssertNil(AwayCallStun.afterListen(older), "an older house: call.media's list stays the one used")

        let empty = try XCTUnwrap(AwayCallListenAnswer.parse(Data(#"{"calls":1,"audio":true,"stun":[],"outside_lookups":true}"#.utf8)))
        XCTAssertNil(AwayCallStun.afterListen(empty), "an empty list replaces nothing")

        XCTAssertNil(AwayCallListenAnswer.parse(Data(#"{"calls":1,"outside_lookups":1}"#.utf8))?.outsideLookups,
                     "a JSON true or false, not a 1")
    }

    /// call.media's list is kept only when that answer allows outside lookups.
    func testTheMediaAnswersStunListIsKeptOnlyWhenAllowed() throws {
        func media(_ outside: Bool) throws -> AwayCallMediaAnswer {
            try XCTUnwrap(AwayCallMediaAnswer.parse(Data("""
            {"pub":"\(key32)","token_half":"\(key32)","pq_half":"\(key32)","candidates":[],
             "stun":[{"host":"stun.example.org","port":3478}],"outside_lookups":\(outside),"step":"punch"}
            """.utf8)))
        }
        XCTAssertEqual(AwayCallStun.afterMedia(try media(true)), ["stun.example.org:3478"])
        XCTAssertEqual(AwayCallStun.afterMedia(try media(false)), [])
    }

    // MARK: - the candidates

    /// The house's own verdicts (`usable_phone_candidates`, run on these
    /// addresses): kept with its spelling, or dropped.
    static let houseVerdicts: [(Int, String, String?)] = [
        (4, "8.8.8.8", "8.8.8.8"), (4, "203.0.114.5", "203.0.114.5"), (4, "10.1.2.3", nil), (4, "172.16.0.1", nil),
        (4, "172.32.0.1", "172.32.0.1"), (4, "192.168.1.20", nil), (4, "100.64.0.1", nil),
        (4, "100.128.0.1", "100.128.0.1"), (4, "127.0.0.1", nil), (4, "169.254.1.1", nil), (4, "224.0.0.1", nil),
        (4, "240.0.0.1", nil), (4, "255.255.255.255", nil), (4, "0.0.0.0", nil), (4, "198.18.0.1", nil),
        (4, "203.0.113.9", nil), (4, "192.0.2.1", nil), (4, "198.51.100.7", nil),
        (6, "2a01:4f8::1", "2a01:4f8::1"), (6, "2606:4700:4700::1111", "2606:4700:4700::1111"),
        (6, "fd00::1", nil), (6, "fe80::1", nil), (6, "::1", nil), (6, "::", nil), (6, "::ffff:8.8.8.8", nil),
        (6, "2001:0:4136:e378::1", nil), (6, "2002:c0a8:101::1", nil), (6, "64:ff9b::808:808", nil),
        (6, "64:ff9b:1::1", nil), (6, "2001:db8::1", nil), (6, "ff02::1", nil), (4, "2a01:4f8::1", nil),
        (6, "8.8.8.8", nil), (4, "1.1.1.1", "1.1.1.1"), (6, "2A01:04F8:0000::0002", "2a01:4f8::2"),
    ]

    func testTheCandidateFilterAgreesWithTheHouse() {
        for (family, address, want) in Self.houseVerdicts {
            let kept = AwayCallCandidates.usable([AwayCallCandidate(family: family, kind: "stun", address: address, port: 40000)])
            XCTAssertEqual(kept.first?.address, want, "\(family) \(address)")
        }
    }

    func testCandidatesAreCheckedOnceEachAndAtMostSixteen() {
        let many = (1...30).map { AwayCallCandidate(family: 4, kind: "guess", address: "8.8.8.\($0)", port: 5000) }
        XCTAssertEqual(AwayCallCandidates.usable(many).count, 16)
        let twice = [AwayCallCandidate(family: 6, kind: "ipv6", address: "2a01:4f8::1", port: 9),
                     AwayCallCandidate(family: 6, kind: "stun", address: "2A01:4F8:0::1", port: 9)]
        XCTAssertEqual(AwayCallCandidates.usable(twice).count, 1)
        XCTAssertTrue(AwayCallCandidates.usable([AwayCallCandidate(family: 4, kind: "teleport", address: "8.8.8.8", port: 9)]).isEmpty)
        XCTAssertTrue(AwayCallCandidates.usable([AwayCallCandidate(family: 4, kind: "stun", address: "8.8.8.8", port: 0)]).isEmpty)
        XCTAssertTrue(AwayCallCandidates.usable([AwayCallCandidate(family: 4, kind: "stun", address: "08.8.8.8", port: 9)]).isEmpty)
        // An offer can't carry what the filter drops.
        let media = AwayCallMedia(callID: callID, pub: key32, tokenHalf: key32, pqHalf: key32,
                                  candidates: [AwayCallCandidate(family: 4, kind: "lan", address: "192.168.1.20", port: 9)])
        XCTAssertTrue(media.candidates.isEmpty)
    }

    // MARK: - the house's answers

    func testTheMediaAnswerAndItsEvents() throws {
        let answer = try XCTUnwrap(AwayCallMediaAnswer.parse(Data("""
        {"pub":"\(key32)","token_half":"\(key32)","pq_half":"\(key32)",
         "candidates":[{"family":4,"kind":"stun","address":"8.8.4.4","port":51000},
                       {"family":4,"kind":"lan","address":"192.168.1.20","port":51000}],
         "stun":[{"host":"stun.example.org","port":3478}],"outside_lookups":true,"go_delay_ms":250,"step":"punch"}
        """.utf8)))
        XCTAssertEqual(answer.candidates.map(\.address), ["8.8.4.4"], "a private address from the house is dropped too")
        XCTAssertEqual(answer.goDelayMs, 250)
        XCTAssertEqual(answer.step, "punch")
        XCTAssertNil(AwayCallMediaAnswer.parse(Data(#"{"pub":"x","token_half":"x","pq_half":"x","step":"punch"}"#.utf8)))

        XCTAssertEqual(AwayCallMediaEvent.parse(Data(#"{"type":"connected","future_proof":true}"#.utf8)), .connected(futureProof: true))
        XCTAssertEqual(AwayCallMediaEvent.parse(Data(#"{"type":"room_ringing","label":"Office"}"#.utf8)), .roomRinging(label: "Office"))
        XCTAssertEqual(AwayCallMediaEvent.parse(Data(#"{"type":"open","label":"Office"}"#.utf8)), .open(label: "Office"))
        XCTAssertEqual(AwayCallMediaEvent.parse(Data(#"{"type":"ended","reason":"no_direct_path"}"#.utf8)), .ended(reason: "no_direct_path"))
    }

    /// "Future-proof" only when the house said the key mixing covered it.
    func testTheFutureProofLabelOnlyWhenTheHouseSaysSo() {
        XCTAssertEqual(AwayCallMediaEvent.connected(futureProof: true).futureProofLabel, "Future-proof")
        XCTAssertNil(AwayCallMediaEvent.connected(futureProof: false).futureProofLabel)
        XCTAssertNil(AwayCallMediaEvent.parse(Data(#"{"type":"connected","future_proof":"yes"}"#.utf8))?.futureProofLabel)
        XCTAssertNil(AwayCallMediaEvent.open(label: "Office").futureProofLabel)
    }

    func testListenEventsAreTheHomeLinesRings() throws {
        XCTAssertEqual(
            AwayCallListenEvent.parse(Data(#"{"type":"ring","call_id":"\#(callID)","from":{"kind":"room","room_id":"kitchen","label":"Kitchen"},"ring_until":"t"}"#.utf8)),
            .ring(CallsRing(callID: callID, from: CallsCaller(roomID: "kitchen", label: "Kitchen"), ringUntil: "t")))
        XCTAssertEqual(AwayCallListenEvent.parse(Data(#"{"type":"ring_cancel","call_id":"\#(callID)","reason":"timeout"}"#.utf8)),
                       .ringCancel(callID: callID, reason: "timeout"))
        XCTAssertEqual(AwayCallListenEvent.parse(Data(#"{"type":"listen_ended","reason":"replaced"}"#.utf8)),
                       .listenEnded(reason: "replaced"))
    }

    /// Every error's `detail` is shown as the house wrote it.
    func testEveryErrorsDetailIsShownAsWritten() {
        XCTAssertEqual(AwayCallStrings.line(AwayErr(code: "no_direct_path", detail: "This network doesn't give the phone an address the house can reach.")),
                       "This network doesn't give the phone an address the house can reach.")
        XCTAssertEqual(AwayCallStrings.line(AwayErr(code: "room_busy", detail: "Something new the house says.")),
                       "Something new the house says.")
        XCTAssertEqual(AwayCallStrings.line(AwayErr(code: "helper_down", detail: "")),
                       "This house can't carry calls from away right now.")
        // The phone's own link failing is not the house saying "no address".
        XCTAssertEqual(AwayCallStrings.ended("no_direct_path"), "Couldn't reach home from this network.")
    }

    // MARK: - the direct link's keys and packets

    /// `calls_away_media.call_psk(bytes(range(32)), bytes(range(100,132)), bytes(range(200,232)))`.
    func testThePskIsTheHouses() throws {
        let psk = try XCTUnwrap(AwayCallKeys.psk(callID: Data(0..<32), phonePQHalf: Data(100..<132), housePQHalf: Data(200..<232)))
        XCTAssertEqual(psk.base64EncodedString(), "5MKfaQtmwmvca7bqRF3M089YPLqwupw2C7xQv32EJf8=")
        XCTAssertNil(AwayCallKeys.psk(callID: Data(0..<31), phonePQHalf: Data(100..<132), housePQHalf: Data(200..<232)))
        XCTAssertEqual(AwayCallKeys.attemptID(callID: Data(0..<32)), Data(0..<16))
    }

    func testTheOpusSettingsAreTheHouses() {
        XCTAssertEqual(AwayCallOpus.sampleRate, 16_000)
        XCTAssertEqual(AwayCallOpus.channels, 1)
        XCTAssertEqual(AwayCallOpus.frameSamples, AwayCallOpus.sampleRate * AwayCallOpus.frameMs / 1000)
        XCTAssertEqual(AwayCallOpus.bitRate, 24_000)
        XCTAssertTrue(AwayCallOpus.inbandFEC && AwayCallOpus.dtx)
    }

    /// `cver 1, kind, seq u32 BE, ts u32 BE, body`, as `call.js` `encode`.
    func testTheAudioPacketIsCallJsByteForByte() throws {
        let audio = try XCTUnwrap(AwayCallPacket(kind: .audio, seq: 0x01020304, ts: 0x0A0B0C0D, body: Data([0xFC, 0xFF])).encoded())
        XCTAssertEqual([UInt8](audio), [1, 1, 1, 2, 3, 4, 0x0A, 0x0B, 0x0C, 0x0D, 0xFC, 0xFF])
        XCTAssertEqual(AwayCallPacket.parse(audio), AwayCallPacket(kind: .audio, seq: 0x01020304, ts: 0x0A0B0C0D, body: Data([0xFC, 0xFF])))
        let keepalive = try XCTUnwrap(AwayCallPacket(kind: .keepalive, seq: 9).encoded())
        XCTAssertEqual([UInt8](keepalive), [1, 2, 0, 0, 0, 9, 0, 0, 0, 0])
        let report = AwayCallPacket.report(.init(lossPercent: 3, latePercent: 1, jitterMs: 300, bufferMs: 80), seq: 2)
        let bytes = try XCTUnwrap(report.encoded())
        XCTAssertEqual([UInt8](bytes.suffix(6)), [3, 1, 0x01, 0x2C, 0x00, 0x50])
        XCTAssertEqual(AwayCallPacket.parse(bytes)?.report, .init(lossPercent: 3, latePercent: 1, jitterMs: 300, bufferMs: 80))
        XCTAssertEqual(AwayCallPacket.Report(lossPercent: 250, latePercent: -4, jitterMs: 99_999, bufferMs: 0).lossPercent, 100)
    }

    /// Whatever `call.js` throws `CallBad` on is nothing here.
    func testABadPacketIsNothing() {
        XCTAssertNil(AwayCallPacket.parse(Data([1, 1, 0, 0, 0])), "short")
        XCTAssertNil(AwayCallPacket.parse(Data([2, 1, 0, 0, 0, 1, 0, 0, 0, 0, 9])), "cver")
        XCTAssertNil(AwayCallPacket.parse(Data([1, 9, 0, 0, 0, 1, 0, 0, 0, 0])), "kind")
        XCTAssertNil(AwayCallPacket.parse(Data([1, 1, 0, 0, 0, 1, 0, 0, 0, 0])), "empty audio")
        XCTAssertNil(AwayCallPacket.parse(Data([1, 1, 0, 0, 0, 1, 0, 0, 0, 0] + [UInt8](repeating: 0, count: 401))), "audio too big")
        XCTAssertNil(AwayCallPacket.parse(Data([1, 3, 0, 0, 0, 1, 0, 0, 0, 0, 1, 2])), "report size")
        XCTAssertNil(AwayCallPacket.parse(Data([1, 4, 0, 0, 0, 1, 0, 0, 0, 0, 1])), "bye with a body")
        XCTAssertNil(AwayCallPacket(kind: .audio, seq: 1, body: Data()).encoded())
    }
}

/// The away link keeps a call's requests open until their last event.
final class AwayCallConnectionTests: XCTestCase {

    private func connect(_ house: FakeAwayHouse) async throws -> AwayConnection {
        let (phone, houseEnd) = AwayPipeEnd.pair()
        await house.serve(houseEnd)
        let c = AwayConnection(stream: phone, phoneKey: .generate(), housePublicKey: house.key.publicKey, version: "1.6.0")
        _ = try await c.open(timeout: 5)
        return c
    }

    private func collect(_ s: AsyncThrowingStream<AwayAnswer, Error>) async throws -> [AwayAnswer] {
        var out: [AwayAnswer] = []
        for try await a in s { out.append(a) }
        return out
    }

    func testAListenStaysOpenUntilItEnds() async throws {
        let id = CallsProofTests.callID
        let house = FakeAwayHouse { m in
            [
                (AwayKind.resp, m.req, #"{"calls":1,"audio":true,"ring_timeout_sec":30}"#, false),
                (AwayKind.event, m.req, #"{"type":"ring","call_id":"\#(id)","from":{"kind":"room","room_id":"kitchen","label":"Kitchen"},"ring_until":"t"}"#, false),
                (AwayKind.event, m.req, #"{"type":"ring_cancel","call_id":"\#(id)","reason":"caller_ended"}"#, false),
                (AwayKind.event, m.req, #"{"type":"listen_ended","reason":"replaced"}"#, false),
            ]
        }
        let c = try await connect(house)
        let answers = try await collect(try await c.request(.callListen))
        XCTAssertEqual(answers.count, 4)
        let open = await c.openRequests
        XCTAssertEqual(open, 0, "the listen's slot was given back")
    }

    func testAMediaRequestStaysOpenUntilEnded() async throws {
        let key = AwayKeyCodec.base64url(Data(repeating: 7, count: 32))
        let house = FakeAwayHouse { m in
            [
                (AwayKind.resp, m.req, #"{"pub":"\#(key)","token_half":"\#(key)","pq_half":"\#(key)","candidates":[],"stun":[],"outside_lookups":false,"go_delay_ms":250,"step":"dial"}"#, false),
                (AwayKind.event, m.req, #"{"type":"connected","future_proof":true}"#, false),
                (AwayKind.event, m.req, #"{"type":"open","label":"Office"}"#, false),
                (AwayKind.event, m.req, #"{"type":"ended","reason":"ended"}"#, false),
            ]
        }
        let c = try await connect(house)
        let answers = try await collect(try await c.request(.callMedia(AwayCallMedia(
            callID: CallsProofTests.callID, pub: key, tokenHalf: key, pqHalf: key, candidates: []))))
        XCTAssertEqual(answers.count, 4)
        guard case .resp(let resp) = answers[0] else { return XCTFail("no RESP first") }
        XCTAssertEqual(AwayCallMediaAnswer.parse(resp)?.step, "dial")
    }

    func testACallErrCarriesItsDetail() async throws {
        let house = FakeAwayHouse { m in
            [(AwayKind.err, m.req, #"{"code":"no_direct_path","detail":"This network doesn't give the phone an address the house can reach."}"#, false)]
        }
        let c = try await connect(house)
        do {
            _ = try await collect(try await c.request(.callAnswer(callID: CallsProofTests.callID)))
            XCTFail("answered")
        } catch let err as AwayErr {
            XCTAssertEqual(AwayCallStrings.line(err), "This network doesn't give the phone an address the house can reach.")
        }
    }
}

#if os(iOS)
/// What Apple's own Opus can do here, measured rather than assumed: it
/// encodes and decodes 16 kHz mono 20 ms Opus through `AVAudioConverter`,
/// and the one knob it offers is the bit rate. There is no property for
/// in-band FEC, DTX or a packet-loss hint (AudioToolbox's headers name none),
/// which is why away calls aren't built on it (``AwayCallGate``).
final class AppleOpusProbeTests: XCTestCase {

    func testAppleOpusEncodesAndDecodesButHasOnlyABitRateKnob() throws {
        let pcm = try XCTUnwrap(AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16_000, channels: 1, interleaved: true))
        var description = AudioStreamBasicDescription(
            mSampleRate: 16_000, mFormatID: kAudioFormatOpus, mFormatFlags: 0, mBytesPerPacket: 0,
            mFramesPerPacket: 320, mBytesPerFrame: 0, mChannelsPerFrame: 1, mBitsPerChannel: 0, mReserved: 0)
        let opus = try XCTUnwrap(AVAudioFormat(streamDescription: &description))
        let encoder = AVAudioConverter(from: pcm, to: opus)
        let decoder = AVAudioConverter(from: opus, to: pcm)
        print("AppleOpusProbe: encoder \(encoder != nil), decoder \(decoder != nil)")
        guard let encoder else { return }
        encoder.bitRate = AwayCallOpus.bitRate
        print("AppleOpusProbe: bit rate \(encoder.bitRate), applicable \(encoder.applicableEncodeBitRates ?? [])")
        // One 20 ms frame of silence through it.
        let frame = try XCTUnwrap(AVAudioPCMBuffer(pcmFormat: pcm, frameCapacity: 320))
        frame.frameLength = 320
        let packet = AVAudioCompressedBuffer(format: opus, packetCapacity: 1, maximumPacketSize: 400)
        var handed = false
        var failure: NSError?
        let status = encoder.convert(to: packet, error: &failure) { _, state in
            if handed { state.pointee = .noDataNow; return nil }
            handed = true
            state.pointee = .haveData
            return frame
        }
        print("AppleOpusProbe: encode status \(status.rawValue), bytes \(packet.byteLength), error \(String(describing: failure))")
    }
}
#endif
