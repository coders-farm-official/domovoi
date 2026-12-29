import CoreGraphics
import Foundation
import ImageIO
import Security
import UniformTypeIdentifiers
import XCTest
@testable import DomovoiKit

/// The typed client over a session, the chat screen on the away path, the
/// controller's lifetime rule, Settings' model and the picture.
final class AwayChatClientTests: XCTestCase {

    private func client(_ house: FakeAwayHouse) async -> (AwayChatClient, AwaySession) {
        let session = AwaySession(enrolment: await fakeEnrolment(house: house), transport: FakeAwayTransport(house: house),
                                  version: "1.5.0", handshakeTimeout: 5)
        return (AwayChatClient(session: session), session)
    }

    func testTheListReadsEveryPage() async throws {
        let house = FakeAwayHouse { m in
            let cursor = m.json["cursor"] as? String
            if cursor == nil {
                return [(.resp, m.req, #"{"threads":[{"id":9,"title":"a","updated_at":"2026-11-27T10:00:00+00:00"}],"next":"p2"}"#, false)]
            }
            return [(.resp, m.req, #"{"threads":[{"id":4,"title":"b","shared":false,"mine":true,"can_write":true}],"next":null}"#, false)]
        }
        let (c, session) = await client(house)
        let list = try await c.threads(archived: false)
        XCTAssertEqual(list.threads.map(\.id), [9, 4])
        XCTAssertEqual(list.threads[1].mine, true)
        let got = await house.received
        XCTAssertEqual(got.map { $0.json["cursor"] as? String }, [nil, "p2"])
        XCTAssertEqual(got.first?.json["archived"] as? Bool, false)
        await session.stop()
    }

    /// `person_id` of each page of a list read, through the client's own page loop.
    private func listPerson(_ first: String, _ second: String) async throws -> AwayListPerson {
        let house = FakeAwayHouse { m in
            if m.json["cursor"] as? String == nil {
                return [(.resp, m.req, #"{"threads":[{"id":9,"title":"a"}],"next":"p2"\#(first)}"#, false)]
            }
            return [(.resp, m.req, #"{"threads":[{"id":4,"title":"b"}],"next":null\#(second)}"#, false)]
        }
        let (c, session) = await client(house)
        let person = try await c.threads(archived: false).person
        await session.stop()
        return person
    }

    func testAListWhosePagesDisagreeOnThePersonReadsAsMixed() async throws {
        let three = #","person_id":3"#, four = #","person_id":4"#, null = #","person_id":null"#
        let a = try await listPerson(three, three)
        XCTAssertEqual(a, .id(3), "pages that agree")
        let b = try await listPerson(three, four)
        XCTAssertEqual(b, .mixed, "two people")
        let c = try await listPerson(three, "")
        XCTAssertEqual(c, .mixed, "only the first page says")
        let d = try await listPerson("", three)
        XCTAssertEqual(d, .mixed, "only the second page says")
        let e = try await listPerson(null, null)
        XCTAssertEqual(e, .nobody)
        let f = try await listPerson("", "")
        XCTAssertEqual(f, .absent)
    }

    /// The same for a history, which reads back page by page.
    private func historyPerson(_ first: String, _ second: String) async throws -> AwayListPerson {
        let house = FakeAwayHouse { m in
            if m.json["before_id"] is NSNull {
                return [(.resp, m.req, #"{"thread":{"id":12},"messages":[{"id":5,"role":"user","content":"x"}],"more":true\#(first)}"#, false)]
            }
            return [(.resp, m.req, #"{"thread":{"id":12},"messages":[{"id":3,"role":"user","content":"hi"}],"more":false\#(second)}"#, false)]
        }
        let (c, session) = await client(house)
        let person = try await c.messages(12).person
        await session.stop()
        return person
    }

    func testAHistoryWhosePagesDisagreeOnThePersonReadsAsMixed() async throws {
        let three = #","person_id":3"#, four = #","person_id":4"#
        let a = try await historyPerson(three, three)
        XCTAssertEqual(a, .id(3))
        let b = try await historyPerson(three, four)
        XCTAssertEqual(b, .mixed)
        let c = try await historyPerson(three, "")
        XCTAssertEqual(c, .mixed)
        let d = try await historyPerson("", "")
        XCTAssertEqual(d, .absent)
    }

    func testHistoryReadsBackToTheStartAndKeepsPictureEntries() async throws {
        let house = FakeAwayHouse { m in
            if m.json["before_id"] is NSNull {
                return [(.resp, m.req, #"{"thread":{"id":12,"title":"x"},"messages":[{"id":5,"role":"user","content":"look","images":[{"kind":"picture"}]},{"id":6,"role":"assistant","content":"a cat"}],"more":true}"#, false)]
            }
            return [(.resp, m.req, #"{"thread":{"id":12},"messages":[{"id":3,"role":"user","content":"hi"}],"more":false}"#, false)]
        }
        let (c, session) = await client(house)
        let list = try await c.messages(12)
        XCTAssertEqual(list.messages.map(\.id), [3, 5, 6])
        XCTAssertEqual(list.messages[1].images.count, 1)
        XCTAssertEqual(list.thread?.id, 12)
        let got = await house.received
        XCTAssertEqual((got.last?.json["before_id"] as? NSNumber)?.int64Value, 5)
        await session.stop()
    }

    func testASendIsItsIdsThenTheHomeStreamsEvents() async throws {
        let house = FakeAwayHouse { m in
            [
                (.resp, m.req, #"{"chat_id":12,"message_id":345,"user_message":{"id":345}}"#, false),
                (.event, m.req, #"{"type":"delta","text":"Milk"}"#, false),
                (.event, m.req, #"{"type":"done","message":{"id":346,"role":"assistant","content":"Milk"}}"#, false),
            ]
        }
        let (c, session) = await client(house)
        let start = try await c.send(chatID: nil, clientID: AwayRequest.newClientID(), text: "list?", picture: nil)
        XCTAssertEqual(start.chatID, 12)
        XCTAssertEqual(start.messageID, 345)
        var events: [ServerEvent] = []
        for try await e in start.events { events.append(e) }
        XCTAssertEqual(events.map(\.name), ["delta", "done"])
        let done: ChatMessage? = events[1].payload()
        XCTAssertEqual(done?.content, "Milk")
        let sent = await house.received.first?.json
        XCTAssertTrue(sent?["chat_id"] is NSNull)
        XCTAssertNil(sent?["admin_grant"], "the home chat never acts as admin on this phone, so away sends no grant")
        await session.stop()
    }

    func testAnErrorEventKeepsItsCodeAndATooLargeOneGetsWords() {
        let e = AwayChatClient.serverEvent(Data(#"{"type":"error","code":"cancelled","detail":"stopped","message":{"id":1}}"#.utf8))
        XCTAssertEqual(e?.name, "error")
        let payload = try? JSONSerialization.jsonObject(with: Data(e!.data.utf8)) as? [String: Any]
        XCTAssertEqual(payload?["code"] as? String, "cancelled")
        XCTAssertNil(payload?["message"])
        let big = AwayChatClient.serverEvent(Data(#"{"type":"error","code":"x","too_large":true}"#.utf8))
        XCTAssertTrue(big!.data.contains(AwayStrings.somethingWrong))
        XCTAssertNil(AwayChatClient.serverEvent(Data("[]".utf8)))
    }

    func testResumeIsNilWithNothingRunningAndEventsWithOne() async throws {
        let house = FakeAwayHouse { m in
            (m.json["chat_id"] as? NSNumber)?.intValue == 1
                ? [(.resp, m.req, #"{"streaming":false}"#, false)]
                : [(.resp, m.req, #"{"streaming":true,"message_id":7}"#, false),
                   (.event, m.req, #"{"type":"delta","text":"so far"}"#, false),
                   (.event, m.req, #"{"type":"error","code":"cancelled","detail":"stopped"}"#, false)]
        }
        let (c, session) = await client(house)
        let none = try await c.resume(1)
        XCTAssertNil(none)
        let some = try await c.resume(2)
        var names: [String] = []
        for try await e in some! { names.append(e.name) }
        XCTAssertEqual(names, ["delta", "error"])
        await session.stop()
    }

    func testCancelAndAnErrThrown() async throws {
        let house = FakeAwayHouse { m in
            (m.json["chat_id"] as? NSNumber)?.intValue == 1
                ? [(.resp, m.req, #"{"cancelled":true}"#, false)]
                : [(.err, m.req, #"{"code":"not_found","detail":"that chat isn't here"}"#, false)]
        }
        let (c, session) = await client(house)
        let cancelled = try await c.cancel(1)
        XCTAssertTrue(cancelled)
        do {
            _ = try await c.messages(2)
            XCTFail("read")
        } catch let err as AwayErr {
            XCTAssertEqual(err.code, "not_found")
        }
        await session.stop()
    }

    func testTheSessionOpensAgainAfterAnIdleClose() async throws {
        let house = FakeAwayHouse { m in [(.resp, m.req, #"{"cancelled":false}"#, false)] }
        let transport = FakeAwayTransport(house: house)
        let session = AwaySession(enrolment: await fakeEnrolment(house: house), transport: transport, version: "1.5.0")
        let c = AwayChatClient(session: session)
        _ = try await c.cancel(1)
        await house.send(.houseBye, 0, #"{"code":"idle"}"#)
        try await Task.sleep(for: .milliseconds(50))
        _ = try await c.cancel(1)
        XCTAssertEqual(transport.opens, 2)
        await session.stop()
        XCTAssertEqual(transport.stops, 1)
        do {
            _ = try await c.cancel(1)
            XCTFail("opened after stop")
        } catch {}
    }

    func testEveryFailureHasItsSharedLine() {
        XCTAssertEqual(awayFailureLine(AwayClosed.silent), "Can't reach your house.")
        XCTAssertEqual(awayFailureLine(AwayClosed.bye("away_off")), "Chat from away is turned off on your house.")
        XCTAssertEqual(awayFailureLine(AwayClosed.bye("revoked")), "Away chat isn't set up for this phone any more.")
        XCTAssertEqual(awayFailureLine(AwayTransportError.notAvailable), "Can't reach your house.")
        XCTAssertEqual(awayFailureLine(AwayErr(code: "unsupported_picture")), "That picture couldn't be sent.")
        XCTAssertEqual(awayFailureLine(AwayErr(code: "too_large"), hadPicture: true), "That picture couldn't be sent.")
        // One text per code (core-0094), shared with Android exactly.
        XCTAssertEqual(awayFailureLine(AwayErr(code: "busy")), "Your house is still answering your last message.")
        XCTAssertEqual(awayFailureLine(AwayErr(code: "rate", retryAfter: 3)), "You're sending messages too fast. Wait a moment.")
        XCTAssertEqual(awayFailureLine(AwayErr(code: "unavailable")), "Your house couldn't answer right now. Try again shortly.")
        XCTAssertEqual(awayFailureLine(AwayErr(code: "ai_off")),
                       "AI is off on this house, so I can only do house commands, like timers, music and announcements.")
        XCTAssertEqual(awayFailureLine(AwayErr(code: "ai_off", detail: "The house's own sentence.")), "The house's own sentence.")
        XCTAssertEqual(awayFailureLine(AwayErr(code: "bad_request")), "Something went wrong.")
        XCTAssertEqual(awayFailureLine(AwayErr(code: "internal")), "Something went wrong.")
        XCTAssertEqual(AwayStrings.internetOff, "Your house's internet setting doesn't allow chat from away.")
        XCTAssertEqual(AwayStrings.setUpAgainAtHome, "Away chat needs setting up again at home.")
        XCTAssertEqual(AwayStrings.connecting, "Connecting to your house…")
        XCTAssertEqual(AwayStrings.offer, "Chat with your house when you're away? You can turn this off any time.")
    }
}

// MARK: - the picture

final class AwayPictureTests: XCTestCase {

    /// A big JPEG with a camera's metadata in it, GPS included.
    private func photo(width: Int, height: Int) throws -> Data {
        let space = CGColorSpaceCreateDeviceRGB()
        // Noise, so the JPEG is large.
        var seed: UInt32 = 7
        var pixels = [UInt8](repeating: 255, count: width * height * 4)
        for i in 0..<(width * height) {
            seed = seed &* 1_103_515_245 &+ 12_345
            pixels[i * 4] = UInt8(truncatingIfNeeded: seed >> 8)
            pixels[i * 4 + 1] = UInt8(truncatingIfNeeded: seed >> 16)
            pixels[i * 4 + 2] = UInt8(truncatingIfNeeded: seed >> 24)
        }
        let ctx = try XCTUnwrap(CGContext(data: &pixels, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4,
                                          space: space, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue))
        let image = try XCTUnwrap(ctx.makeImage())
        let out = NSMutableData()
        let dest = try XCTUnwrap(CGImageDestinationCreateWithData(out as CFMutableData, UTType.jpeg.identifier as CFString, 1, nil))
        let meta: [CFString: Any] = [
            kCGImageDestinationLossyCompressionQuality: 1.0,
            kCGImagePropertyGPSDictionary: [kCGImagePropertyGPSLatitude: 51.5, kCGImagePropertyGPSLongitude: 0.12,
                                            kCGImagePropertyGPSLatitudeRef: "N", kCGImagePropertyGPSLongitudeRef: "W"],
            kCGImagePropertyExifDictionary: [kCGImagePropertyExifUserComment: "secret place",
                                             kCGImagePropertyExifDateTimeOriginal: "2026:11:27 10:00:00"],
            kCGImagePropertyTIFFDictionary: [kCGImagePropertyTIFFMake: "PhoneCo", kCGImagePropertyTIFFModel: "One"],
        ]
        CGImageDestinationAddImage(dest, image, meta as CFDictionary)
        XCTAssertTrue(CGImageDestinationFinalize(dest))
        return out as Data
    }

    func testAPhotoIsShrunkStrippedAndHashed() throws {
        let original = try photo(width: 3000, height: 2000)
        XCTAssertGreaterThan(original.count, 1_048_576)
        let source = try XCTUnwrap(CGImageSourceCreateWithData(original as CFData, nil))
        let had = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any]
        XCTAssertNotNil(had?[kCGImagePropertyGPSDictionary], "the fixture really carries GPS")

        let p = try XCTUnwrap(AwayPicture.prepare(original))
        XCTAssertEqual(max(p.width, p.height), 1024)
        XCTAssertEqual(min(p.width, p.height), 683)
        XCTAssertLessThanOrEqual(p.jpeg.count, 1_048_576)
        XCTAssertEqual(p.jpeg.prefix(3), Data([0xFF, 0xD8, 0xFF]))
        XCTAssertEqual(p.sha256, AwayPicture.hex(p.jpeg))
        XCTAssertEqual(p.sha256.count, 64)
        let out = try XCTUnwrap(CGImageSourceCreateWithData(p.jpeg as CFData, nil))
        let props = CGImageSourceCopyPropertiesAtIndex(out, 0, nil) as? [CFString: Any] ?? [:]
        XCTAssertNil(props[kCGImagePropertyGPSDictionary])
        let exif = props[kCGImagePropertyExifDictionary] as? [CFString: Any] ?? [:]
        XCTAssertNil(exif[kCGImagePropertyExifUserComment])
        XCTAssertNil(exif[kCGImagePropertyExifDateTimeOriginal])
        let tiff = props[kCGImagePropertyTIFFDictionary] as? [CFString: Any] ?? [:]
        XCTAssertNil(tiff[kCGImagePropertyTIFFMake])
        XCTAssertNil(CGImageSourceCopyMetadataAtIndex(out, 0, nil).flatMap {
            CGImageMetadataCopyStringValueWithPath($0, nil, "exif:UserComment" as CFString)
        })
    }

    func testASmallPictureKeepsItsSize() throws {
        let p = try XCTUnwrap(AwayPicture.prepare(try photo(width: 400, height: 300)))
        XCTAssertEqual(p.width, 400)
        XCTAssertEqual(p.height, 300)
    }

    func testNotAPictureIsNil() {
        XCTAssertNil(AwayPicture.prepare(Data("hello".utf8)))
    }
}

// MARK: - the controller and Settings

@MainActor
final class AwayModelTests: XCTestCase {

    private let server = "http://192.168.1.20:6369"

    typealias Calls = AwayCalls

    private func model(_ house: FakeAwayHouse, keys: AwayKeyStore = AwayKeyStore(), calls: Calls = Calls(),
                       available: Bool = true, stopDelay: Double = 0.05,
                       directories: AwayTorDirectories? = nil) -> (AwayModel, FakeAwayTransport) {
        let transport = FakeAwayTransport(house: house, available: available)
        let api = AwayEnrolApi(deviceID: { "ios-1" }, identity: { AwayTestIdentity.publicKey }) { m, p, b, h throws(DomovoiError) in try calls.call(m, p, b, h) }
        let server = self.server
        let m = AwayModel(keys: keys, api: api, transport: transport, version: "1.5.0", server: { server },
                          stopDelay: stopDelay, directories: directories)
        return (m, transport)
    }

    private func enrolled(_ house: FakeAwayHouse) async -> AwayKeyStore {
        let keys = AwayKeyStore()
        keys.keep(await fakeEnrolment(house: house, server: server))
        return keys
    }

    func testAwayIsTheOutOfReachShellAndNothingElse() {
        XCTAssertTrue(awayIsAway(.localMedia(.outOfReach)))
        XCTAssertFalse(awayIsAway(.workspace))
        XCTAssertFalse(awayIsAway(.connecting))
        XCTAssertFalse(awayIsAway(.pairing))
        XCTAssertFalse(awayIsAway(.localMedia(.noServer)))
        XCTAssertFalse(awayIsAway(.localMedia(.choseThisPhone)))
    }

    func testTorRunsOnlyWithTheChatOpenAndThePhoneAway() async {
        let house = FakeAwayHouse()
        let (m, transport) = model(house, keys: await enrolled(house))
        let c = m.controller
        c.chatOpened()
        XCTAssertFalse(c.running, "at home: today's path")
        XCTAssertFalse(c.awayPath)
        c.chatClosed()
        c.homeChanged(atHome: false)
        XCTAssertFalse(c.running, "away, but the chat isn't open")
        c.chatOpened()
        XCTAssertTrue(c.running)
        XCTAssertNotNil(c.link)
        let ready = await awayEventually { c.phase == .ready }
        XCTAssertTrue(ready)
        XCTAssertEqual(transport.opens, 1)
    }

    func testItStopsShortlyAfterTheChatCloses() async {
        let house = FakeAwayHouse()
        let (m, transport) = model(house, keys: await enrolled(house), stopDelay: 0.1)
        let c = m.controller
        c.homeChanged(atHome: false)
        c.chatOpened()
        c.chatClosed()
        XCTAssertTrue(c.running, "a grace first")
        c.chatOpened()
        try? await Task.sleep(for: .milliseconds(200))
        XCTAssertTrue(c.running, "reopened inside the grace: still running")
        c.chatClosed()
        let stopped = await awayEventually { !c.running }
        XCTAssertTrue(stopped)
        let engineStopped = await awayEventually { transport.stops == 1 }
        XCTAssertTrue(engineStopped)
        XCTAssertNil(c.link)
        XCTAssertEqual(c.phase, .off)
    }

    func testItStopsAtOnceInTheBackgroundAndAtHome() async {
        let house = FakeAwayHouse()
        let (m, _) = model(house, keys: await enrolled(house), stopDelay: 60)
        let c = m.controller
        c.homeChanged(atHome: false)
        c.chatOpened()
        XCTAssertTrue(c.running)
        c.activeChanged(false)
        XCTAssertFalse(c.running, "never in the background")
        c.activeChanged(true)
        XCTAssertTrue(c.running)
        c.homeChanged(atHome: true)
        XCTAssertFalse(c.running, "home: today's path")
    }

    func testTheKeyFileIsWrittenBeforeTorAndDeletedWhenItStops() async throws {
        let house = FakeAwayHouse()
        let dirs = AwayTorDirectories(root: FileManager.default.temporaryDirectory
            .appendingPathComponent("away-tor-\(UUID().uuidString)", isDirectory: true))
        defer { try? FileManager.default.removeItem(at: dirs.root) }
        let (m, _) = model(house, keys: await enrolled(house), directories: dirs)
        let c = m.controller
        c.homeChanged(atHome: false)
        c.chatOpened()
        let names = try FileManager.default.contentsOfDirectory(atPath: dirs.auth.path)
        XCTAssertEqual(names, [String(repeating: "a", count: 56) + ".auth_private"])
        c.activeChanged(false)
        let gone = await awayEventually {
            ((try? FileManager.default.contentsOfDirectory(atPath: dirs.auth.path)) ?? ["x"]).isEmpty
        }
        XCTAssertTrue(gone)
    }

    /// TOR-3: once the last enrolment is gone, Tor's own state and cache go
    /// too, after Tor has stopped; while keys remain they stay.
    func testTorsStateAndCacheGoWithTheLastEnrolment() async throws {
        let house = FakeAwayHouse()
        let dirs = AwayTorDirectories(root: FileManager.default.temporaryDirectory
            .appendingPathComponent("away-tor-\(UUID().uuidString)", isDirectory: true))
        defer { try? FileManager.default.removeItem(at: dirs.root) }
        let keys = await enrolled(house)
        let (m, _) = model(house, keys: keys, directories: dirs)
        let c = m.controller
        c.homeChanged(atHome: false)
        c.chatOpened()
        XCTAssertTrue(c.running)
        let fm = FileManager.default
        try Data("consensus".utf8).write(to: dirs.cache.appendingPathComponent("consensus"))
        try Data("state".utf8).write(to: dirs.state.appendingPathComponent("state"))

        // Stopped with the keys kept: Tor's state and cache stay.
        c.activeChanged(false)
        _ = await awayEventually { !c.running }
        for _ in 0..<200 { await Task.yield() }
        XCTAssertTrue(fm.fileExists(atPath: dirs.state.appendingPathComponent("state").path))

        // The last keys go: so do they.
        keys.wipe()
        c.keysChanged()
        let gone = await awayEventually {
            !fm.fileExists(atPath: dirs.state.path) && !fm.fileExists(atPath: dirs.cache.path)
                && !fm.fileExists(atPath: dirs.auth.path)
        }
        XCTAssertTrue(gone, "Tor's state or cache outlived the last enrolment")
    }

    func testNoEngineIsCantReachAndNoKeysIsNoAwayPath() async {
        let house = FakeAwayHouse()
        let (m, _) = model(house, keys: await enrolled(house), available: false)
        m.controller.homeChanged(atHome: false)
        m.controller.chatOpened()
        XCTAssertEqual(m.controller.phase, .failed(AwayStrings.unreachable))
        XCTAssertFalse(m.engineAvailable)
        let (bare, _) = model(house)
        bare.controller.homeChanged(atHome: false)
        bare.controller.chatOpened()
        XCTAssertFalse(bare.controller.awayPath)
        XCTAssertFalse(bare.controller.running)
    }

    func testSilenceMeansAskTheHouseNextTimeHome() async throws {
        let house = FakeAwayHouse()
        await house.setSilent(true)
        let keys = await enrolled(house)
        let calls = Calls()
        calls.answers["GET /api/away/status"] = .success(Data(#"{"house":"on","enrolled":false,"state":null}"#.utf8))
        let (m, _) = model(house, keys: keys, calls: calls)
        m.controller.homeChanged(atHome: false)
        m.controller.chatOpened()
        let failed = await awayEventually { m.controller.phase == .failed(AwayStrings.unreachable) }
        XCTAssertTrue(failed)
        XCTAssertTrue(keys.needsRecheck(server))
        // Away, no status is asked.
        await m.checkAtHome()
        XCTAssertTrue(calls.seen.isEmpty)
        m.controller.chatClosed()
        m.controller.homeChanged(atHome: true)
        await m.checkAtHome()
        XCTAssertEqual(calls.seen, ["GET /api/away/status"])
        // An unsigned enrolled:false never destroys the keys (R7F-IOS-ID-1):
        // kept, and said.
        XCTAssertTrue(m.enrolled, "an unsigned enrolled:false wiped the keys")
        XCTAssertTrue(m.maybeLapsed)
        XCTAssertFalse(m.lapsed)
        XCTAssertEqual(m.line, AwayStrings.mayNotBeSetUp)
        // The person's "Set up again" is what replaces them.
        calls.answers["POST /api/away/enroll"] = .success(Data("""
        {"onion":"\(String(repeating: "f", count: 56)).onion","port":80,"house_noise_pub":"\(AwayKeyCodec.base64url(house.key.publicKey))","proto":1,"state":"ready"}
        """.utf8))
        let before = try XCTUnwrap(keys.enrolment)
        await m.setUpAgainHere()
        let after = try XCTUnwrap(keys.enrolment, "set up again")
        XCTAssertNotEqual(before.noisePrivate, after.noisePrivate)
        XCTAssertFalse(m.maybeLapsed)
    }

    /// R7F-IOS-ID-5: a Turn off whose wipe the Keychain refused says so.
    func testAWipeTheKeychainRefusesIsSaid() async {
        final class StuckKeychain: KeychainItems, @unchecked Sendable {
            let inner = InMemoryKeychain()
            func set(_ secret: Data, account: String) throws { try inner.set(secret, account: account) }
            func get(account: String) throws -> Data? { try inner.get(account: account) }
            func remove(account: String) throws { throw TokenVaultError.keychain(errSecInteractionNotAllowed) }
        }
        let house = FakeAwayHouse()
        let keys = AwayKeyStore(items: StuckKeychain())
        let first = await fakeEnrolment(house: house, server: server)
        XCTAssertTrue(keys.keep(first))
        XCTAssertFalse(keys.wipe(), "a refused delete reported as done")
        let second = await fakeEnrolment(house: house, server: server)
        XCTAssertTrue(keys.keep(second))
        let calls = Calls()
        let (m, _) = model(house, keys: keys, calls: calls)
        m.controller.homeChanged(atHome: true)
        await m.turnOff()
        XCTAssertEqual(m.line, AwayStrings.keysNotRemoved)
    }

    func testTheHousesReasonsAreSaidAtHome() async {
        let house = FakeAwayHouse()
        let keys = await enrolled(house)
        let calls = Calls()
        calls.answers["GET /api/away/status"] = .success(Data(#"{"house":"internet_off","enrolled":true,"state":null}"#.utf8))
        let (m, _) = model(house, keys: keys, calls: calls)
        await m.checkAtHome(force: true)
        XCTAssertEqual(m.line, AwayStrings.internetOff)
        XCTAssertTrue(m.enrolled)
        calls.answers["GET /api/away/status"] = .success(Data(#"{"house":"away_off","enrolled":true,"state":null}"#.utf8))
        await m.checkAtHome(force: true)
        XCTAssertEqual(m.line, AwayStrings.awayOff)
    }

    func testTheOfferAfterPairingTurnsItOn() async {
        let house = FakeAwayHouse()
        let calls = Calls()
        calls.answers["POST /api/away/enroll"] = .success(Data("""
        {"onion":"\(String(repeating: "e", count: 56)).onion","port":80,"house_noise_pub":"\(AwayKeyCodec.base64url(house.key.publicKey))","proto":1,"state":"ready"}
        """.utf8))
        calls.answers["GET /api/away/status"] = .success(Data(#"{"house":"on","enrolled":false,"state":null}"#.utf8))
        let keys = AwayKeyStore()
        let (m, _) = model(house, keys: keys, calls: calls)
        await m.paired()
        XCTAssertTrue(m.offerUp)
        m.offerAnswered(true)
        XCTAssertFalse(m.offerUp)
        let on = await awayEventually { m.enrolled }
        XCTAssertTrue(on)
        XCTAssertEqual(keys.enrolment?.onion, String(repeating: "e", count: 56) + ".onion")
        await m.paired()
        XCTAssertFalse(m.offerUp, "already set up: no offer")
    }

    func testNotNowKeepsNothingAndARefusalIsSaid() async {
        let house = FakeAwayHouse()
        let calls = Calls()
        calls.answers["POST /api/away/enroll"] = .failure(.refused(ApiFailure(status: 409, message: "",
                                                                              body: #"{"detail":"x","code":"away_off"}"#)))
        calls.answers["GET /api/away/status"] = .success(Data(#"{"house":"on","enrolled":false,"state":null}"#.utf8))
        let (m, _) = model(house, calls: calls)
        await m.paired()
        XCTAssertTrue(m.offerUp)
        m.offerAnswered(false)
        XCTAssertEqual(calls.seen, ["GET /api/away/status"], "Not now enrols nothing")
        await m.turnOn()
        XCTAssertFalse(m.enrolled)
        XCTAssertEqual(m.line, AwayStrings.awayOff)
    }

    func testOffIsADeleteAndAWipe() async {
        let house = FakeAwayHouse()
        let keys = await enrolled(house)
        let calls = Calls()
        let (m, _) = model(house, keys: keys, calls: calls)
        XCTAssertTrue(m.enrolled)
        await m.turnOff()
        XCTAssertEqual(calls.seen, ["DELETE /api/away/enroll"])
        XCTAssertFalse(m.enrolled)
        XCTAssertNil(keys.enrolment)
    }

    func testForgettingTheServerTurnsItOffFirst() async {
        let house = FakeAwayHouse()
        let keys = await enrolled(house)
        let calls = Calls()
        let (m, _) = model(house, keys: keys, calls: calls)
        await m.parting("http://192.168.1.30:6369")
        XCTAssertTrue(calls.seen.isEmpty, "not this server's keys")
        await m.parting(server)
        XCTAssertEqual(calls.seen, ["DELETE /api/away/enroll"])
        XCTAssertNil(keys.enrolment)
    }
}


/// The real client tells a send's `writing` hook right before the request goes
/// out on a connection, and not when the house couldn't be reached.
final class AwayWritingHookTests: XCTestCase {
    private final class Flag: @unchecked Sendable {
        private let lock = NSLock()
        private var _set = false
        private var _seenAtRequest: Bool?
        var isSet: Bool { lock.withLock { _set } }
        func set() { lock.withLock { _set = true } }
        var seenAtRequest: Bool? { lock.withLock { _seenAtRequest } }
        func requestArrived() { lock.withLock { _seenAtRequest = _set } }
    }

    func testTheHookRunsBeforeTheHouseGetsTheRequest() async throws {
        let flag = Flag()
        let house = FakeAwayHouse { m in
            if m.json["text"] != nil { flag.requestArrived() }
            return [(.resp, m.req, #"{"chat_id":12,"message_id":345}"#, false)]
        }
        let session = AwaySession(enrolment: await fakeEnrolment(house: house), transport: FakeAwayTransport(house: house),
                                  version: "1.5.0", handshakeTimeout: 5)
        let client = AwayChatClient(session: session)
        _ = try await client.send(chatID: nil, clientID: AwayRequest.newClientID(), text: "hi", picture: nil,
                                  writing: { flag.set() })
        XCTAssertTrue(flag.isSet)
        XCTAssertEqual(flag.seenAtRequest, true, "the mark was made before the house saw the request")
        await session.stop()
    }

    func testTheHookDoesNotRunWhenTheHouseCantBeReached() async {
        let flag = Flag()
        let house = FakeAwayHouse { m in [(.resp, m.req, #"{"chat_id":12,"message_id":345}"#, false)] }
        let transport = FakeAwayTransport(house: house)
        transport.failOpens = 1
        let session = AwaySession(enrolment: await fakeEnrolment(house: house), transport: transport,
                                  version: "1.5.0", handshakeTimeout: 5)
        let client = AwayChatClient(session: session)
        do {
            _ = try await client.send(chatID: nil, clientID: AwayRequest.newClientID(), text: "hi", picture: nil,
                                      writing: { flag.set() })
            XCTFail("reached a house that wasn't there")
        } catch {}
        XCTAssertFalse(flag.isSet, "nothing was written to a house that couldn't be reached")
        await session.stop()
    }
}
