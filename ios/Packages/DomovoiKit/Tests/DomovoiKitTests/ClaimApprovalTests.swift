import Foundation
import XCTest
@testable import DomovoiKit

/// Claim approval (1.5.0, claim_requests.py on origin/wf/claim-approval):
/// the asker's states, the approver's card, a device key that needs a yes,
/// "Who's using this phone?", the event envelope and the still cat.
@MainActor
final class ClaimApprovalTests: XCTestCase {

    private let server = "http://192.168.1.20:6369"
    private let otherServer = "http://192.168.1.21:6369"
    private let deviceID = "ios-1"
    private let farFuture = "2099-01-01T00:00:00.123456+00:00"

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    // MARK: - the rig

    /// A house whose answers a test sets per "METHOD /path".
    private final class House: @unchecked Sendable {
        private let lock = NSLock()
        private var routes: [String: [StubURLProtocol.Answer]] = [:]
        private var _seen: [String] = []
        private var _keys: [String: [String?]] = [:]

        /// Answer `line` with `answers` in turn; the last one repeats.
        func on(_ line: String, _ answers: StubURLProtocol.Answer...) {
            lock.lock(); routes[line] = answers; lock.unlock()
        }

        var seen: [String] { lock.lock(); defer { lock.unlock() }; return _seen }
        /// A line whose answer waits for ``release()``.
        private var _hold: String?
        var hold: String? {
            get { lock.lock(); defer { lock.unlock() }; return _hold }
            set { lock.lock(); _hold = newValue; lock.unlock() }
        }
        private let gate = DispatchSemaphore(value: 0)
        func release() { gate.signal() }
        func count(_ line: String) -> Int { seen.filter { $0 == line }.count }
        /// The device keys `line` was sent with, in order.
        func keys(_ line: String) -> [String?] { lock.lock(); defer { lock.unlock() }; return _keys[line] ?? [] }

        func install() {
            StubURLProtocol.dispatch { [self] request in
                guard let url = request.url,
                      let parts = URLComponents(url: url, resolvingAgainstBaseURL: false)
                else { return .json("{}", status: 404) }
                let method = request.httpMethod ?? "GET"
                let line = "\(method) \(parts.path)"
                if line == "GET /api/health" {
                    let challenge = parts.queryItems?.first { $0.name == "challenge" }?.value
                    return .json((try? TestIdentity.real.healthBody(challenge: challenge)) ?? "{}")
                }
                lock.lock()
                let held = _hold == line
                _seen.append(line)
                _keys[line, default: []].append(request.value(forHTTPHeaderField: deviceKeyHeader))
                var answer = StubURLProtocol.Answer.json("{}", status: 404)
                if var queue = routes[line], !queue.isEmpty {
                    answer = queue[0]
                    if queue.count > 1 { queue.removeFirst() }
                    routes[line] = queue
                }
                lock.unlock()
                if held { _ = gate.wait(timeout: .now() + 5) }
                return answer
            }
        }
    }

    private func shell(_ house: House, owner: DeviceOwner? = nil, deviceKey: String? = "device-key-AAAAAAAAAAAA")
        -> (ShellModel, DeviceOwnerBook) {
        house.install()
        let store = InMemoryShellStore(serverURL: server, token: "household-abc")
        store.trustServer(server, identity: TestIdentity.real.pin)
        let container = AppContainer(
            store: store,
            vault: TokenVault(items: InMemoryKeychain()),
            lock: HouseholdLock(),
            clock: { 0 },
            configuration: StubURLProtocol.session(timeout: 10)
        )
        let book = DeviceOwnerBook(place: SavedStateBox(), vault: ClaimKeyVault(items: InMemoryKeychain()))
        let model = ShellModel(
            container: container,
            deviceSelf: { [deviceID] in DeviceSelf(deviceID: deviceID, name: "iPhone", userAgent: "ua") },
            listeners: PlayerListenerStore(place: SavedStateBox()),
            owners: book,
            serverAnsweredAtStart: true
        )
        if let owner { book.rememberDeviceOwner(owner, claimKey: "alex-claim-AAAAAAAA", for: server) }
        if let deviceKey { container.deviceKeys.rememberDeviceKey(deviceKey, for: server) }
        model.ownersChanged()
        model.sharedScreenAnswered(false)
        model.claims.pollInterval = .milliseconds(20)
        return (model, book)
    }

    private func body(_ line: String) -> [String: Any]? {
        let parts = line.split(separator: " ", maxSplits: 1).map(String.init)
        guard let request = StubURLProtocol.recorded.last(where: {
            $0.httpMethod == parts[0] && $0.url?.path == parts[1]
        }), let data = request.httpBody else { return nil }
        return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
    }

    private static let sam = Person(id: 7, name: "Sam")

    private static let elsewhere = #"{"detail":"Sam is already claimed by another phone or browser. To add this one too, an admin can do it on the dashboard under People, or sign in as admin on this phone.","code":"claimed_elsewhere","approval":{"available":true}}"#

    private static func pending(_ id: String = "cr_aaaaaaaaaaaaaaaaaaaaaaaa", kind: String = "claim",
                                person: String = "7", status: String = "pending", extra: String = "") -> String {
        #"{"id":"\#(id)","kind":"\#(kind)","person_id":\#(person),"status":"\#(status)","collected":false,"created_at":"2026-11-30T03:10:00+00:00","expires_at":"2099-01-01T00:00:00+00:00","answered_at":null,"match_code":"4821","proposed_name":null\#(extra)}"#
    }

    private let asks = "/api/devices/ios-1/claim-requests"
    private let one = "/api/devices/ios-1/claim-requests/cr_aaaaaaaaaaaaaaaaaaaaaaaa"

    // MARK: - the asker

    /// `claimed_elsewhere` by its code: the house's sentence as is, and the
    /// ask offered because one of Sam's devices can say yes.
    func testClaimedElsewhereOffersTheAskWithTheHousesWords() async {
        let house = House()
        house.on("PUT /api/devices/ios-1/person", .json(Self.elsewhere, status: 403))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        let out = await claimHere(shell, personID: 7)
        XCTAssertFalse(out.ok)
        XCTAssertEqual(.takenByAnother, out.refusal)
        let offer = out.offer(for: Self.sam)
        XCTAssertEqual(true, offer?.approvalAvailable)
        XCTAssertTrue(offer?.detail.hasPrefix("Sam is already claimed by another phone or browser.") == true)
        XCTAssertEqual("Ask Sam's devices", ClaimStrings.askDevices("Sam"))
    }

    /// Refusals are classified by `code` first, as Android (Main's review).
    func testRefusalsAreClassifiedByCode() {
        XCTAssertEqual(.needsApproval, claimRefusal(status: 403, detail: "say \"this is me\" again", code: "claim_needs_approval"),
                       "claim_needs_approval is not can't-prove")
        XCTAssertEqual(.cantProve, claimRefusal(status: 403, detail: "x", code: "claim_key_required"))
        XCTAssertEqual(.needsAdmin, claimRefusal(status: 403, detail: "x", code: "claim_needs_admin"))
        XCTAssertEqual(.sharedScreen, claimRefusal(status: 409, detail: "x", code: "shared_screen"))
        XCTAssertEqual(.other, claimRefusal(status: 409, detail: "x", code: "claim_not_needed"), "not a shared screen")
        XCTAssertEqual(.other, claimRefusal(status: 409, detail: "x", code: "claim_request_pending"), "not a shared screen")
        XCTAssertEqual(.sharedScreen, claimRefusal(status: 409, detail: "this is a shared screen", code: nil),
                       "only a codeless 409 is an older server's shared screen")
        XCTAssertEqual(.gone, claimRefusal(status: 404, detail: "x", code: "not_found"))
    }

    /// claim_needs_approval keeps the claim key and offers "Ask <Name>'s
    /// devices" (a device-key ask), never "this is me" again.
    func testNeedsApprovalKeepsTheClaimKeyAndOffersTheKeyAsk() async {
        let house = House()
        house.on("PUT /api/devices/ios-1/person", .json(
            #"{"detail":"this phone said \"this is me\" before claims had keys; one of Sam's devices has to confirm it first","code":"claim_needs_approval"}"#,
            status: 403))
        house.on("POST \(asks)", .json(Self.pending(kind: "device_key"), status: 201))
        house.on("GET \(one)", .json(Self.pending(kind: "device_key")))
        let (shell, book) = shell(house, owner: DeviceOwner(id: 7, name: "Sam"))
        defer { shell.stop() }
        let page = PeopleThisPhoneModel(shell: shell)
        defer { page.stop() }
        page.press(Self.sam, claim: true)
        let refused = await awayEventually { page.refused != nil }
        XCTAssertTrue(refused)
        XCTAssertEqual(.needsApproval, page.refused?.refusal)
        XCTAssertTrue(page.refusalOffersKeyAsk)
        XCTAssertFalse(page.refusalOffersDashboard)
        XCTAssertEqual("alex-claim-AAAAAAAA", book.claimKey(for: server), "the claim key was dropped")
        page.askForKey(Self.sam)
        let asked = await awayEventually { shell.claims.ask?.kind == .deviceKey }
        XCTAssertTrue(asked)
        XCTAssertEqual("device_key", body("POST \(asks)")?["kind"] as? String)
    }

    /// An older server: no code, but the sentence still says it. No approval.
    func testTheSentenceAloneStillMeansClaimedElsewhere() {
        XCTAssertEqual(.takenByAnother, claimRefusal(
            status: 403, detail: "Sam is already claimed by another phone or browser. Ask an admin.", code: nil))
        XCTAssertEqual(.takenByAnother, claimRefusal(status: 403, detail: "anything", code: "claimed_elsewhere"))
        XCTAssertEqual(.other, claimRefusal(status: 403, detail: "anything", code: "claim_blocked"))
        let out = ClaimOutcome(ok: false, message: "Sam is already claimed by another phone or browser.",
                               refusal: .takenByAnother)
        XCTAssertEqual(false, out.offer(for: Self.sam)?.approvalAvailable)
    }

    /// Pending, then a yes: the collecting read's claim key and device are
    /// stored once, exactly as after "This is me", and polling stops.
    func testAPendingAskThatIsApprovedIsCollectedOnce() async {
        let house = House()
        house.on("POST \(asks)", .json(Self.pending(), status: 201))
        let collected = Self.pending(status: "approved", extra: #","claim_key":"sam-claim-BBBBBBBB","device":{"device_id":"ios-1","name":"iPhone","owner_person_id":7,"owner_person_name":"Sam","owner_claimed_at":"2026-11-30T03:11:00+00:00","claim_key":"sam-claim-BBBBBBBB"}"#)
        house.on("GET \(one)", .json(Self.pending()), .json(collected),
                 .json(Self.pending(status: "approved", extra: #","collected":true"#)))
        let (shell, book) = shell(house)
        defer { shell.stop() }
        let asked = await shell.claims.submit(.claim, personID: 7, personName: "Sam")
        XCTAssertEqual(.asked, asked)
        XCTAssertEqual(7, body("POST \(asks)")?["person_id"] as? Int)
        XCTAssertEqual("Waiting for one of Sam's devices to say yes…", shell.claims.ask.map(ClaimStrings.line))
        XCTAssertEqual("4821", shell.claims.ask?.matchCode)
        let done = await awayEventually { shell.claims.ask?.status == "approved" }
        XCTAssertTrue(done, "the yes was never read")
        XCTAssertEqual(7, book.deviceOwner(for: server)?.id)
        XCTAssertEqual("sam-claim-BBBBBBBB", book.claimKey(for: server))
        XCTAssertEqual("This phone is Sam's now.", shell.claims.ask.map(ClaimStrings.line))
        let reads = house.count("GET \(one)")
        for _ in 0..<20 { try? await Task.sleep(for: .milliseconds(10)) }
        XCTAssertEqual(reads, house.count("GET \(one)"), "still polling after the yes")
        XCTAssertEqual(2, reads)
        // Every ask call proves this phone by its device key.
        XCTAssertEqual(["device-key-AAAAAAAAAAAA"], house.keys("POST \(asks)"))
    }

    /// A read of the ask that lands after a house switch is not applied:
    /// the collected yes is never taken as the new house's (Main's review).
    func testACollectedReadThatLandsAfterASwitchIsNotApplied() async {
        let house = House()
        house.on("POST \(asks)", .json(Self.pending(), status: 201))
        house.on("GET \(one)", .json(Self.collectedFor7))
        let (shell, _) = shell(house)
        defer { shell.stop(); house.release() }
        shell.claims.pollInterval = .seconds(60)
        await shell.claims.submit(.claim, personID: 7, personName: "Sam")
        house.hold = "GET \(one)"
        let epoch = shell.rebuildEpoch
        let read = Task { await shell.claims.poll() }
        let sent = await awayEventually { house.count("GET \(one)") == 1 }
        XCTAssertTrue(sent)
        shell.container.store.trustServer(otherServer, identity: TestIdentity.real.pin)
        XCTAssertTrue(shell.container.store.setServerURL(otherServer))
        house.release()
        await read.value
        XCTAssertEqual("pending", shell.claims.ask?.status, "the old house's yes was applied after the switch")
        XCTAssertEqual(epoch, shell.rebuildEpoch)
        XCTAssertNil(shell.owners.deviceOwner(for: otherServer), "the new house got the old house's owner")
    }

    /// The echo of our own yes can arrive while a read sent before the yes
    /// is in flight: it awaits that read and reads again, so the collected
    /// answer is seen and no blocking refresh runs.
    func testTheEchoAwaitsAReadInFlightAndRunsNoRefresh() async {
        let house = House()
        house.on("POST \(asks)", .json(Self.pending(), status: 201))
        house.on("GET \(one)", .json(Self.pending()), .json(Self.collectedFor7))
        let (shell, book) = shell(house)
        defer { shell.stop(); house.release() }
        shell.claims.pollInterval = .seconds(60)
        await shell.claims.submit(.claim, personID: 7, personName: "Sam")
        house.hold = "GET \(one)"
        let early = Task { await shell.claims.poll() }
        let sent = await awayEventually { house.count("GET \(one)") == 1 }
        XCTAssertTrue(sent)
        let epoch = shell.rebuildEpoch
        shell.deviceOwnerEventArrived(StateEvent(type: "device_owner_changed",
            frame: #"{"type":"device_owner_changed","device_id":"ios-1","owner_person_id":7}"#))
        house.hold = nil
        house.release()
        await early.value
        let collected = await awayEventually { book.deviceOwner(for: server)?.id == 7 }
        XCTAssertTrue(collected, "the echo never read the ask again")
        for _ in 0..<500 { await Task.yield() }
        XCTAssertEqual(epoch, shell.rebuildEpoch, "our own yes ran a blocking refresh")
        XCTAssertEqual(2, house.count("GET \(one)"))
    }

    /// A waiting ask stops being read at another house and is read again
    /// once its house is active again.
    func testAWaitingAskIsReadAgainBackAtItsHouse() async {
        let house = House()
        house.on("POST \(asks)", .json(Self.pending(), status: 201))
        house.on("GET \(one)", .json(Self.pending()))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        await shell.claims.submit(.claim, personID: 7, personName: "Sam")
        _ = await awayEventually { house.count("GET \(one)") >= 1 }
        // Both known, so switching away keeps the first one's trust.
        shell.container.store.upsertKnownServer(url: server, name: "Home")
        shell.container.store.upsertKnownServer(url: otherServer, name: "Cabin")
        shell.container.store.trustServer(otherServer, identity: TestIdentity.real.pin)
        XCTAssertTrue(shell.container.store.setServerURL(otherServer))
        shell.personIdentityMayHaveMoved()
        for _ in 0..<10 { try? await Task.sleep(for: .milliseconds(20)) }
        let stopped = house.count("GET \(one)")
        for _ in 0..<10 { try? await Task.sleep(for: .milliseconds(20)) }
        XCTAssertEqual(stopped, house.count("GET \(one)"), "read at another house")
        XCTAssertTrue(shell.claims.ask?.pending ?? false)
        XCTAssertTrue(shell.container.store.setServerURL(server))
        shell.personIdentityMayHaveMoved()
        let again = await awayEventually { house.count("GET \(one)") >= stopped + 2 }
        XCTAssertTrue(again, "the waiting ask was never read again back home")
    }

    /// Settings' "Ask to confirm this phone" keeps the house's refusal for
    /// the place that asked.
    func testAKeyAskRefusalIsKeptForSettings() async {
        let house = House()
        house.on("POST /api/devices/register", .json(#"{"device_id":"ios-1","name":"iPhone","owner_person_id":null,"shared_screen":false,"device_key":null,"device_key_ok":false,"device_key_pending":{"reason":"lost","person_id":null,"person_name":null,"has_chats":true,"via":["admin"],"approval":{"available":false},"request":null}}"#))
        house.on("POST \(asks)", .json(#"{"detail":"an ask is already waiting","code":"claim_request_pending"}"#, status: 409),
                 .json(Self.pending(kind: "device_key", person: "null"), status: 201))
        house.on("GET \(one)", .json(Self.pending(kind: "device_key", person: "null")))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        await shell.register()
        _ = await shell.claims.askForKey()
        XCTAssertEqual("an ask is already waiting", shell.claims.keyAskRefusal)
        _ = await shell.claims.askForKey()
        XCTAssertNil(shell.claims.keyAskRefusal, "a later ask that went out still shows the old refusal")
        XCTAssertEqual(.deviceKey, shell.claims.ask?.kind)
    }

    func testADeniedAskSaysSo() async {
        let house = House()
        house.on("POST \(asks)", .json(Self.pending(), status: 201))
        house.on("GET \(one)", .json(Self.pending(status: "denied")))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        await shell.claims.submit(.claim, personID: 7, personName: "Sam")
        let done = await awayEventually { shell.claims.ask?.status == "denied" }
        XCTAssertTrue(done)
        XCTAssertEqual("Sam's device said no.", shell.claims.ask.map(ClaimStrings.line))
    }

    /// core-0192: a replacement ask closed after five wrong codes says so.
    func testAnAskClosedAfterFiveWrongCodesSaysSo() async {
        let house = House()
        house.on("POST \(asks)", .json(Self.pending(), status: 201))
        house.on("GET \(one)", .json(Self.pending(status: "closed", extra: #","closed_reason":"too_many_wrong_codes""#)))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        await shell.claims.submit(.claim, personID: 7, personName: "Sam")
        let done = await awayEventually { shell.claims.ask?.status == "closed" }
        XCTAssertTrue(done)
        XCTAssertEqual("too_many_wrong_codes", shell.claims.ask?.closedReason)
        XCTAssertEqual("Closed: the code was typed wrong five times. Ask again, or ask an admin.",
                       shell.claims.ask.map(ClaimStrings.line))
        XCTAssertEqual("Closed: the code was typed wrong five times. Ask again, or ask an admin.",
                       shell.claims.ask.map(ClaimStrings.keyLine))
        XCTAssertFalse(shell.claims.ask?.pending ?? true, "a closed ask is not read again")
    }

    /// "Sam's device said no." goes once a later direct claim lands, and on
    /// any change of owner; a waiting ask stays (devcore check).
    func testAnEarlierNoGoesWhenAClaimLandsOrTheOwnerMoves() async {
        let house = House()
        house.on("POST \(asks)", .json(Self.pending(), status: 201))
        house.on("GET \(one)", .json(Self.pending(status: "denied")))
        house.on("PUT /api/devices/ios-1/person",
                 .json(#"{"device_id":"ios-1","name":"iPhone","owner_person_id":7,"owner_person_name":"Sam","claim_key":"sam-claim-AAAAAAAAAAAA"}"#))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        await shell.claims.submit(.claim, personID: 7, personName: "Sam")
        let denied = await awayEventually { shell.claims.ask?.status == "denied" }
        XCTAssertTrue(denied)
        XCTAssertEqual("Sam's device said no.", shell.claims.ask.map(ClaimStrings.line))
        let out = await claimHere(shell, personID: 7)
        XCTAssertTrue(out.ok, out.message)
        XCTAssertNil(shell.claims.ask, "the earlier no outlived a claim that landed")

        // Any owner change clears a finished result too; a waiting ask stays.
        let other = House()
        other.on("POST \(asks)", .json(Self.pending(), status: 201))
        other.on("GET \(one)", .json(Self.pending(status: "denied")))
        let (second, book) = self.shell(other)
        defer { second.stop() }
        await second.claims.submit(.claim, personID: 7, personName: "Sam")
        _ = await awayEventually { second.claims.ask?.status == "denied" }
        book.rememberDeviceOwner(DeviceOwner(id: 4, name: "Alex"), claimKey: "alex-claim-AAAAAAAA", for: server)
        second.ownersChanged()
        XCTAssertNil(second.claims.ask, "an owner change left the earlier no")
    }

    func testAnAskThatRanOutSaysNoAnswer() async {
        let house = House()
        house.on("POST \(asks)", .json(Self.pending(), status: 201))
        house.on("GET \(one)", .json(Self.pending(status: "expired")))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        await shell.claims.submit(.claim, personID: 7, personName: "Sam")
        let done = await awayEventually { shell.claims.ask?.status == "expired" }
        XCTAssertTrue(done)
        XCTAssertEqual("No answer. Try again, or ask an admin.", shell.claims.ask.map(ClaimStrings.line))
    }

    /// Anyone but the asker gets 404: read as run out.
    func testA404ReadIsRunOut() async {
        let house = House()
        house.on("POST \(asks)", .json(Self.pending(), status: 201))
        house.on("GET \(one)", .json(#"{"detail":"claim request not found"}"#, status: 404))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        await shell.claims.submit(.claim, personID: 7, personName: "Sam")
        let done = await awayEventually { shell.claims.ask?.status == "expired" }
        XCTAssertTrue(done)
    }

    func testCancelDeletesTheAsk() async {
        let house = House()
        house.on("POST \(asks)", .json(Self.pending(), status: 201))
        house.on("GET \(one)", .json(Self.pending()))
        house.on("DELETE \(one)", .json(Self.pending(status: "cancelled")))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        await shell.claims.submit(.claim, personID: 7, personName: "Sam")
        await shell.claims.cancel()
        XCTAssertNil(shell.claims.ask)
        XCTAssertEqual(1, house.count("DELETE \(one)"))
        let reads = house.count("GET \(one)")
        for _ in 0..<10 { try? await Task.sleep(for: .milliseconds(10)) }
        XCTAssertEqual(reads, house.count("GET \(one)"), "still polling after cancel")
    }

    func testTooManyAsksSaysTheHousesSentence() async {
        let house = House()
        let detail = "too many asks from this phone or browser: wait 10 minutes and try again, or ask an admin"
        house.on("POST \(asks)", .json(#"{"detail":"\#(detail)","code":"too_many_requests"}"#, status: 429))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        let out = await shell.claims.submit(.claim, personID: 7, personName: "Sam")
        XCTAssertEqual(.refused(detail), out)
        XCTAssertNil(shell.claims.ask)
    }

    func testAPendingAskAlreadyOutSaysTheHousesSentence() async {
        let house = House()
        house.on("POST \(asks)", .json(#"{"detail":"this phone or browser is already waiting for a yes for Sam: cancel that first","code":"claim_request_pending"}"#, status: 409))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        let out = await shell.claims.submit(.newPerson, name: "Kim")
        XCTAssertEqual(.refused("this phone or browser is already waiting for a yes for Sam: cancel that first"), out)
    }

    /// The house's `claim_request_answered` for this phone reads the ask now.
    func testTheAnsweredEventReadsTheAskAtOnce() async {
        let house = House()
        house.on("POST \(asks)", .json(Self.pending(), status: 201))
        house.on("GET \(one)", .json(Self.pending(status: "denied")))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        shell.claims.pollInterval = .seconds(60)
        await shell.claims.submit(.claim, personID: 7, personName: "Sam")
        shell.claims.eventArrived(StateEvent(type: "claim_request_answered",
            frame: #"{"type":"claim_request_answered","request_id":"cr_aaaaaaaaaaaaaaaaaaaaaaaa","device_id":"android-9"}"#))
        for _ in 0..<10 { try? await Task.sleep(for: .milliseconds(10)) }
        XCTAssertEqual(0, house.count("GET \(one)"), "another device's answer was read as this one's")
        shell.claims.eventArrived(StateEvent(type: "claim_request_answered",
            frame: #"{"type":"claim_request_answered","request_id":"cr_aaaaaaaaaaaaaaaaaaaaaaaa","device_id":"ios-1"}"#))
        let done = await awayEventually { shell.claims.ask?.status == "denied" }
        XCTAssertTrue(done)
    }

    /// The house's `device_owner_changed` echo of this phone's own ask being
    /// collected: read the ask, no blocking refresh of its own.
    func testTheOwnerEchoOfOurOwnAskRunsNoBlockingRefresh() async {
        let house = House()
        house.on("POST \(asks)", .json(Self.pending(), status: 201))
        house.on("GET \(one)", .json(Self.collectedFor7))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        shell.claims.pollInterval = .seconds(60)
        await shell.claims.submit(.claim, personID: 7, personName: "Sam")
        let epoch = shell.rebuildEpoch
        shell.deviceOwnerEventArrived(StateEvent(type: "device_owner_changed",
            frame: #"{"type":"device_owner_changed","device_id":"ios-1","owner_person_id":7}"#))
        let read = await awayEventually { house.count("GET \(one)") == 1 }
        XCTAssertTrue(read, "the echo did not read the ask")
        for _ in 0..<500 { await Task.yield() }
        XCTAssertEqual(epoch, shell.rebuildEpoch)
        XCTAssertNil(shell.clearingText)
    }

    private static let collectedFor7 = pending(status: "approved", extra: #","claim_key":"sam-claim-BBBBBBBB","device":{"device_id":"ios-1","name":"iPhone","owner_person_id":7,"owner_person_name":"Sam","owner_claimed_at":"2026-11-30T03:11:00+00:00","claim_key":"sam-claim-BBBBBBBB"}"#)

    /// Main's HIGH: once an ask is answered (approved, on screen until OK),
    /// an admin giving the phone to someone else is the house's change, not
    /// our echo: the full refresh runs, admin ends.
    func testAnAdminsChangeAfterAnAnsweredAskRunsTheFullRefresh() async {
        let house = House()
        house.on("POST \(asks)", .json(Self.pending(kind: "new_person", person: "null"), status: 201))
        house.on("GET \(one)", .json(Self.pending(kind: "new_person", person: "9", status: "approved",
            extra: #","claim_key":"new-claim-CCCCCCCC","device":{"device_id":"ios-1","name":"iPhone","owner_person_id":9,"owner_person_name":"Robin","owner_claimed_at":"2026-11-30T03:11:00+00:00","claim_key":"new-claim-CCCCCCCC"}"#)))
        house.on("POST /api/devices/register", .json(#"{"device_id":"ios-1","name":"iPhone","owner_person_id":4,"owner_person_name":"Alex","shared_screen":false,"device_key_ok":true}"#))
        let (shell, book) = shell(house)
        defer { shell.stop() }
        await shell.claims.submit(.newPerson, name: "Robin")
        let approved = await awayEventually { shell.claims.ask?.status == "approved" }
        XCTAssertTrue(approved)
        XCTAssertEqual(9, book.deviceOwner(for: server)?.id)
        XCTAssertFalse(shell.claims.expects(owner: .some(4)), "an answered ask claims nothing")
        XCTAssertFalse(shell.claims.expects(owner: .some(9)), "not even its own person")
        let epoch = shell.rebuildEpoch
        let reads = house.count("GET \(one)")
        shell.deviceOwnerEventArrived(StateEvent(type: "device_owner_changed",
            frame: #"{"type":"device_owner_changed","device_id":"ios-1","owner_person_id":4}"#))
        let refreshed = await awayEventually { shell.rebuildEpoch == epoch + 1 && shell.clearingText == nil }
        XCTAssertTrue(refreshed, "the admin's change ran no full refresh")
        XCTAssertEqual(reads, house.count("GET \(one)"), "the answered ask was read again instead")
    }

    /// A waiting ask made of another house never takes this house's word.
    func testAWaitingAskOfAnotherHouseClaimsNothing() async {
        let house = House()
        house.on("POST \(asks)", .json(Self.pending(), status: 201))
        house.on("GET \(one)", .json(Self.pending()))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        shell.claims.pollInterval = .seconds(60)
        await shell.claims.submit(.claim, personID: 7, personName: "Sam")
        XCTAssertTrue(shell.claims.expects(owner: .some(7)))
        shell.container.store.trustServer(otherServer, identity: TestIdentity.real.pin)
        XCTAssertTrue(shell.container.store.setServerURL(otherServer))
        XCTAssertFalse(shell.claims.expects(owner: .some(7)), "an ask of another house matched")
    }

    /// A waiting ask whose read doesn't store the owner the house named: the
    /// owner moved another way, and the full refresh runs.
    func testAnEchoThatTheAskDoesNotExplainRunsTheFullRefresh() async {
        let house = House()
        house.on("POST \(asks)", .json(Self.pending(), status: 201))
        house.on("GET \(one)", .json(Self.pending()))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        shell.claims.pollInterval = .seconds(60)
        await shell.claims.submit(.claim, personID: 7, personName: "Sam")
        let epoch = shell.rebuildEpoch
        shell.deviceOwnerEventArrived(StateEvent(type: "device_owner_changed",
            frame: #"{"type":"device_owner_changed","device_id":"ios-1","owner_person_id":7}"#))
        let refreshed = await awayEventually { shell.rebuildEpoch == epoch + 1 }
        XCTAssertTrue(refreshed)
        XCTAssertEqual(1, house.count("GET \(one)"), "the ask was read first")
    }

    // MARK: - the approver

    private static let approverRow = #"[{"id":"cr_bbbbbbbbbbbbbbbbbbbbbbbb","kind":"claim","person_id":3,"proposed_name":null,"asker_device_id":"android-9","asker_name":"Pixel 8","asker_kind":"Android phone","created_at":"2026-11-30T03:10:00+00:00","expires_at":"2099-01-01T00:00:00.5+00:00","match_code":"4821","replaces_key":false,"admin_only":false}]"#

    func testTheApproverCardComesFromTheEventAndAYesIsSent() async {
        let house = House()
        house.on("GET /api/people/3/claim-requests", .json("[]"), .json(Self.approverRow))
        house.on("POST /api/claim-requests/cr_bbbbbbbbbbbbbbbbbbbbbbbb/answer",
                 .json(#"{"id":"cr_bbbbbbbbbbbbbbbbbbbbbbbb","status":"approved"}"#))
        let (shell, _) = shell(house, owner: DeviceOwner(id: 3, name: "Alex"))
        defer { shell.stop() }
        await shell.claims.refreshApprovals()
        XCTAssertTrue(shell.claims.cards.isEmpty)
        // Another person's event: nothing read.
        shell.claims.eventArrived(StateEvent(type: "claim_request",
            frame: #"{"type":"claim_request","person_id":4,"request_id":"cr_x"}"#))
        shell.claims.eventArrived(StateEvent(type: "claim_request",
            frame: #"{"type":"claim_request","person_id":3,"request_id":"cr_bbbbbbbbbbbbbbbbbbbbbbbb"}"#))
        let shown = await awayEventually { shell.claims.cards.count == 1 }
        XCTAssertTrue(shown, "the card never came")
        XCTAssertEqual(2, house.count("GET /api/people/3/claim-requests"))
        let row = shell.claims.cards[0]
        XCTAssertEqual("A phone wants to be Alex's too: Pixel 8 (Android phone). Is it yours?",
                       ClaimStrings.approverCard(row, personName: shell.claims.approverName))
        XCTAssertEqual("It should show the code 4821.", row.matchCode.map(ClaimStrings.shouldShowCode))
        // The approver proves itself by its device key.
        XCTAssertEqual(["device-key-AAAAAAAAAAAA"], Array(house.keys("GET /api/people/3/claim-requests").suffix(1)))
        await shell.claims.answer(row, yes: true)
        XCTAssertEqual("yes", body("POST /api/claim-requests/cr_bbbbbbbbbbbbbbbbbbbbbbbb/answer")?["answer"] as? String)
        XCTAssertEqual(["device-key-AAAAAAAAAAAA"],
                       house.keys("POST /api/claim-requests/cr_bbbbbbbbbbbbbbbbbbbbbbbb/answer"))
        XCTAssertTrue(shell.claims.cards.isEmpty, "the answered card stayed")
        XCTAssertNil(shell.claims.answerNote)
    }

    /// The first answer wins: a later one is a 409, said plainly.
    func testAnAnswerAlreadyGivenIsSaidPlainly() async {
        let house = House()
        house.on("GET /api/people/3/claim-requests", .json(Self.approverRow))
        house.on("POST /api/claim-requests/cr_bbbbbbbbbbbbbbbbbbbbbbbb/answer",
                 .json(#"{"detail":"this request was already answered, cancelled, or ran out of time","code":"claim_request_closed"}"#, status: 409))
        let (shell, _) = shell(house, owner: DeviceOwner(id: 3, name: "Alex"))
        defer { shell.stop() }
        await shell.claims.refreshApprovals()
        let row = try? XCTUnwrap(shell.claims.cards.first)
        guard let row else { return }
        await shell.claims.answer(row, yes: false)
        XCTAssertEqual(ClaimStrings.alreadyAnswered, shell.claims.answerNote)
        XCTAssertTrue(shell.claims.cards.isEmpty)
    }

    /// A key replacement: the code is typed and sent; a wrong one keeps the card.
    func testAWrongCodeKeepsTheCard() async {
        let house = House()
        house.on("GET /api/people/3/claim-requests", .json(#"[{"id":"cr_cccccccccccccccccccccccc","kind":"device_key","person_id":3,"asker_device_id":"ios-1x","asker_name":"Old iPhone","asker_kind":"iPhone","expires_at":"2099-01-01T00:00:00+00:00","match_code":null,"replaces_key":false,"admin_only":false}]"#))
        house.on("POST /api/claim-requests/cr_cccccccccccccccccccccccc/answer",
                 .json(#"{"detail":"type the 4-digit code the asking phone or browser shows to say yes (4 tries left)","code":"claim_code_mismatch"}"#, status: 403))
        let (shell, _) = shell(house, owner: DeviceOwner(id: 3, name: "Alex"))
        defer { shell.stop() }
        await shell.claims.refreshApprovals()
        guard let row = shell.claims.cards.first else { return XCTFail("no card") }
        XCTAssertNil(row.matchCode)
        XCTAssertTrue(row.asksForCode, "a first-key yes types the code too (core-0196)")
        await shell.claims.answer(row, yes: true, code: " 1234 ")
        XCTAssertEqual("1234", body("POST /api/claim-requests/cr_cccccccccccccccccccccccc/answer")?["code"] as? String)
        XCTAssertEqual("type the 4-digit code the asking phone or browser shows to say yes (4 tries left)",
                       shell.claims.answerNote, "the house's detail, tries left included, as sent (core-0192)")
        XCTAssertEqual(1, shell.claims.cards.count, "a wrong code took the card away")
    }

    /// core-0185: a replacement of a key used in the last day (`admin_only`)
    /// offers only No unless an admin is live here; a yes without one sends
    /// nothing.
    func testAnAdminOnlyReplacementOffersOnlyNoWithoutALiveAdmin() async {
        let house = House()
        house.on("GET /api/people/3/claim-requests", .json(#"[{"id":"cr_ffffffffffffffffffffffff","kind":"device_key","person_id":3,"asker_device_id":"ios-1x","asker_name":"Old iPhone","asker_kind":"iPhone","expires_at":"2099-01-01T00:00:00+00:00","match_code":null,"replaces_key":true,"admin_only":true}]"#))
        let (shell, _) = shell(house, owner: DeviceOwner(id: 3, name: "Alex"))
        defer { shell.stop() }
        await shell.claims.refreshApprovals()
        guard let row = shell.claims.cards.first else { return XCTFail("no card") }
        XCTAssertFalse(shell.claims.adminLive)
        XCTAssertFalse(shell.claims.offersYes(row))
        XCTAssertEqual("Old iPhone (iPhone) asks for a new key as Alex's. Yes signs out the device called Old iPhone that uses this key now.",
                       ClaimStrings.approverCard(row, personName: "Alex"))
        await shell.claims.answer(row, yes: true, code: "1234")
        XCTAssertEqual(0, house.count("POST /api/claim-requests/cr_ffffffffffffffffffffffff/answer"))
        XCTAssertEqual(ClaimStrings.adminOnly, shell.claims.answerNote)
        // A first key is any approver's; a replacement is an admin's alone.
        XCTAssertTrue(shell.claims.offersYes(ClaimApproverRow(id: "x", kind: "device_key")))
        XCTAssertFalse(shell.claims.offersYes(ClaimApproverRow(id: "y", kind: "device_key", replacesKey: true)))
    }

    /// Owner decisions (core-0196): every device-key yes carries the typed
    /// code (a first key too), and a replacement of a lost key offers only No
    /// unless an admin is signed in on this phone now.
    func testDeviceKeyYesesTypeTheCodeAndAReplacementIsAnAdminsAlone() async {
        let house = House()
        house.on("GET /api/people/3/claim-requests", .json(#"[{"id":"cr_hhhhhhhhhhhhhhhhhhhhhhhh","kind":"device_key","person_id":3,"asker_device_id":"ios-3","asker_name":"New iPhone","asker_kind":"iPhone","expires_at":"2099-01-01T00:00:00+00:00","match_code":"7777","replaces_key":false,"admin_only":false},{"id":"cr_iiiiiiiiiiiiiiiiiiiiiiii","kind":"device_key","person_id":3,"asker_device_id":"ios-4","asker_name":"Lost iPhone","asker_kind":"iPhone","expires_at":"2099-01-01T00:00:00+00:00","match_code":null,"replaces_key":true,"admin_only":false}]"#))
        house.on("POST /api/claim-requests/cr_hhhhhhhhhhhhhhhhhhhhhhhh/answer", .json(#"{"id":"cr_hhhhhhhhhhhhhhhhhhhhhhhh","status":"approved"}"#))
        let (shell, _) = shell(house, owner: DeviceOwner(id: 3, name: "Alex"))
        defer { shell.stop() }
        await shell.claims.refreshApprovals()
        XCTAssertEqual(2, shell.claims.cards.count)
        let first = shell.claims.cards[0], replace = shell.claims.cards[1]
        XCTAssertTrue(first.asksForCode)
        XCTAssertTrue(shell.claims.offersYes(first))
        await shell.claims.answer(first, yes: true, code: "7777")
        XCTAssertEqual("7777", body("POST /api/claim-requests/cr_hhhhhhhhhhhhhhhhhhhhhhhh/answer")?["code"] as? String)
        XCTAssertFalse(shell.claims.adminLive)
        XCTAssertFalse(shell.claims.offersYes(replace), "a replacement offered Yes without a live admin")
        await shell.claims.answer(replace, yes: true, code: "1234")
        XCTAssertEqual(0, house.count("POST /api/claim-requests/cr_iiiiiiiiiiiiiiiiiiiiiiii/answer"))
        XCTAssertEqual(ClaimStrings.replaceAdminOnly, shell.claims.answerNote)
        XCTAssertEqual("The device that says yes will ask for this code: 4821.", ClaimStrings.keyCode("4821"))
    }

    /// R7F-IOS-ID-3: a key only from the POST 201 of a device-key ask; one in
    /// a poll's answer is never kept.
    func testAKeyInAPollAnswerIsNeverKept() async {
        let house = House()
        house.on("POST \(asks)", .json(Self.pending(), status: 201))
        house.on("GET \(one)", .json(Self.pending(extra: #","device_key":"planted-key-AAAAAAAAAAAAAAAAAAAAAAAAAAAA""#)))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        shell.claims.pollInterval = .seconds(60)
        await shell.claims.submit(.claim, personID: 7, personName: "Sam")
        await shell.claims.poll()
        XCTAssertNil(shell.container.deviceKeys.pendingKey(for: server), "a key from a GET was kept")
    }

    /// R7F-IOS-ID-2: an admin claim goes only to the house its Bearer came from.
    func testAnAdminClaimRefusesAnotherHouse() async {
        let house = House()
        house.on("PUT /api/devices/ios-1/person", .json(#"{"device_id":"ios-1","name":"iPhone","owner_person_id":7}"#))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        let out = await claimHere(shell, personID: 7, admin: ["Authorization": "Bearer x"], onlyAt: otherServer)
        XCTAssertFalse(out.ok)
        XCTAssertEqual(ClaimStrings.houseChangedTryAgain, out.message)
        XCTAssertEqual(0, house.count("PUT /api/devices/ios-1/person"), "another house's Bearer was sent")
    }

    /// core-0185: a device-key yes for a phone whose person changed since it
    /// asked is a 409; said plainly, and the card goes.
    func testAYesForAPhoneThatChangedHandsIsSaidPlainly() async {
        let house = House()
        house.on("GET /api/people/3/claim-requests", .json(#"[{"id":"cr_gggggggggggggggggggggggg","kind":"device_key","person_id":3,"asker_device_id":"ios-2","asker_name":"Kim's iPhone","asker_kind":"iPhone","expires_at":"2099-01-01T00:00:00+00:00","match_code":"5555","replaces_key":false,"admin_only":false}]"#))
        house.on("POST /api/claim-requests/cr_gggggggggggggggggggggggg/answer",
                 .json(#"{"detail":"this phone or browser's key or person changed since it asked: ask again","code":"claim_request_closed"}"#, status: 409))
        let (shell, _) = shell(house, owner: DeviceOwner(id: 3, name: "Alex"))
        defer { shell.stop() }
        await shell.claims.refreshApprovals()
        guard let row = shell.claims.cards.first else { return XCTFail("no card") }
        await shell.claims.answer(row, yes: true)
        XCTAssertEqual(ClaimStrings.changedSinceAsked, shell.claims.answerNote)
        XCTAssertTrue(shell.claims.cards.isEmpty)
    }

    /// core-0185: the phone that holds the key says "No, keep mine": a no,
    /// proven by its own key.
    func testTheKeyHolderCanSayNo() async {
        let house = House()
        house.on("POST /api/claim-requests/cr_3/answer", .json(#"{"id":"cr_3","status":"denied"}"#))
        let (shell, _) = shell(house, owner: DeviceOwner(id: 3, name: "Alex"))
        defer { shell.stop() }
        shell.claims.eventArrived(StateEvent(type: "device_key_replace_requested",
            frame: #"{"type":"device_key_replace_requested","device_id":"ios-1","request_id":"cr_3"}"#))
        XCTAssertEqual(["cr_3"], shell.claims.replaceAsks)
        await shell.claims.refuseReplace("cr_3")
        XCTAssertEqual("no", body("POST /api/claim-requests/cr_3/answer")?["answer"] as? String)
        XCTAssertEqual(["device-key-AAAAAAAAAAAA"], house.keys("POST /api/claim-requests/cr_3/answer"))
        XCTAssertTrue(shell.claims.replaceAsks.isEmpty)
        XCTAssertEqual("No, keep mine", ClaimStrings.noKeepMine)
    }

    /// "No, keep mine" keeps the card until the house has the no; a failure
    /// says so plainly. The ask is the house's that sent it: another house
    /// never shows it.
    func testNoKeepMineKeepsTheCardUntilTheNoLandsAndIsTiedToItsHouse() async {
        let house = House()
        house.on("POST /api/claim-requests/cr_4/answer", .json(#"{"detail":"busy"}"#, status: 500),
                 .json(#"{"id":"cr_4","status":"denied"}"#))
        let (shell, _) = shell(house, owner: DeviceOwner(id: 3, name: "Alex"))
        defer { shell.stop() }
        shell.claims.eventArrived(StateEvent(type: "device_key_replace_requested",
            frame: #"{"type":"device_key_replace_requested","device_id":"ios-1","request_id":"cr_4"}"#))
        await shell.claims.refuseReplace("cr_4")
        XCTAssertEqual(["cr_4"], shell.claims.replaceAsks, "the card went before the no reached the house")
        XCTAssertEqual("Couldn't send your no. Try again.", shell.claims.answerNote)
        await shell.claims.refuseReplace("cr_4")
        XCTAssertTrue(shell.claims.replaceAsks.isEmpty)

        shell.claims.eventArrived(StateEvent(type: "device_key_replace_requested",
            frame: #"{"type":"device_key_replace_requested","device_id":"ios-1","request_id":"cr_5"}"#))
        XCTAssertEqual(["cr_5"], shell.claims.replaceAsks)
        shell.container.store.trustServer(otherServer, identity: TestIdentity.real.pin)
        XCTAssertTrue(shell.container.store.setServerURL(otherServer))
        XCTAssertTrue(shell.claims.replaceAsks.isEmpty, "house A's replace ask shown at house B")
        await shell.claims.refuseReplace("cr_5")
        XCTAssertEqual(0, house.count("POST /api/claim-requests/cr_5/answer"), "answered at the wrong house")
    }

    /// "No, keep mine" has its own slot: an approver's answer in flight
    /// never blocks it.
    func testNoKeepMineIsNotBlockedByAnAnswerInFlight() async {
        let house = House()
        house.on("GET /api/people/3/claim-requests", .json(Self.approverRow3))
        house.on("POST /api/claim-requests/cr_bbbbbbbbbbbbbbbbbbbbbbbb/answer", .json(#"{"id":"cr_bbbbbbbbbbbbbbbbbbbbbbbb","status":"approved"}"#))
        house.on("POST /api/claim-requests/cr_6/answer", .json(#"{"id":"cr_6","status":"denied"}"#))
        let (shell, _) = shell(house, owner: DeviceOwner(id: 3, name: "Alex"))
        defer { shell.stop(); house.release() }
        await shell.claims.refreshApprovals()
        guard let row = shell.claims.cards.first else { return XCTFail("no card") }
        house.hold = "POST /api/claim-requests/cr_bbbbbbbbbbbbbbbbbbbbbbbb/answer"
        let answer = Task { await shell.claims.answer(row, yes: true) }
        _ = await awayEventually { shell.claims.answering != nil }
        shell.claims.eventArrived(StateEvent(type: "device_key_replace_requested",
            frame: #"{"type":"device_key_replace_requested","device_id":"ios-1","request_id":"cr_6"}"#))
        await shell.claims.refuseReplace("cr_6")
        XCTAssertEqual(1, house.count("POST /api/claim-requests/cr_6/answer"), "the no was dropped while an answer was out")
        XCTAssertTrue(shell.claims.replaceAsks.isEmpty)
        house.hold = nil
        house.release()
        await answer.value
    }

    private static let approverRow3 = #"[{"id":"cr_bbbbbbbbbbbbbbbbbbbbbbbb","kind":"claim","person_id":3,"proposed_name":null,"asker_device_id":"android-9","asker_name":"Pixel 8","asker_kind":"Android phone","created_at":"2026-11-30T03:10:00+00:00","expires_at":"2099-01-01T00:00:00.5+00:00","match_code":"4821","replaces_key":false,"admin_only":false}]"#

    /// A shared screen, or a phone without its device key, can't approve:
    /// nothing is read.
    func testAPhoneWithoutItsKeyReadsNoCards() async {
        let house = House()
        house.on("GET /api/people/3/claim-requests", .json(Self.approverRow))
        let (shell, _) = shell(house, owner: DeviceOwner(id: 3, name: "Alex"), deviceKey: nil)
        defer { shell.stop() }
        await shell.claims.refreshApprovals()
        XCTAssertTrue(shell.claims.cards.isEmpty)
        XCTAssertEqual(0, house.count("GET /api/people/3/claim-requests"))
    }

    func testTheReplaceAskEventIsOnlyThisPhones() async {
        let house = House()
        let (shell, _) = shell(house, owner: DeviceOwner(id: 3, name: "Alex"))
        defer { shell.stop() }
        shell.claims.eventArrived(StateEvent(type: "device_key_replace_requested",
            frame: #"{"type":"device_key_replace_requested","device_id":"android-9","request_id":"cr_1"}"#))
        shell.claims.eventArrived(StateEvent(type: "device_key_replace_requested",
            frame: #"{"type":"device_key_replace_requested","data":{"device_id":"ios-1","request_id":"cr_2"}}"#))
        XCTAssertTrue(shell.claims.replaceAsks.isEmpty, "another device's, or a nested frame, was taken")
        shell.claims.eventArrived(StateEvent(type: "device_key_replace_requested",
            frame: #"{"type":"device_key_replace_requested","device_id":"ios-1","request_id":"cr_3"}"#))
        XCTAssertEqual(["cr_3"], shell.claims.replaceAsks)
    }

    // MARK: - a device key that needs a yes

    private static let keyPendingRegistration = #"{"device_id":"ios-1","name":"iPhone","owner_person_id":3,"owner_person_name":"Alex","shared_screen":false,"device_key":null,"device_key_ok":null,"device_key_pending":{"reason":"person","person_id":3,"person_name":"Alex","has_chats":true,"via":["approval","admin"],"approval":{"available":true},"request":null}}"#

    /// The registration says a yes is needed: said, never a start-over. The
    /// ask's 201 key is kept INACTIVE and presented only on the ask's own
    /// calls; the yes makes it this phone's device key.
    func testADeviceKeyAskKeepsItsKeyInactiveUntilTheYes() async {
        let house = House()
        house.on("POST /api/devices/register", .json(Self.keyPendingRegistration))
        house.on("POST \(asks)", .json(Self.pending(kind: "device_key", person: "3",
            extra: #","device_key":"pending-key-CCCCCCCCCCCCCCCC""#), status: 201))
        house.on("GET \(one)", .json(Self.pending(kind: "device_key", person: "3")),
                 .json(Self.pending(kind: "device_key", person: "3", status: "approved",
                                    extra: #","collected":true"#)))
        house.on("GET /api/chat/threads", .json(#"{"threads":[]}"#))
        let (shell, _) = shell(house, owner: DeviceOwner(id: 3, name: "Alex"), deviceKey: nil)
        defer { shell.stop() }
        shell.claims.pollInterval = .seconds(60)
        let keys = shell.container.deviceKeys
        await shell.register()
        XCTAssertEqual("person", shell.claims.keyPending?.reason)
        XCTAssertTrue(shell.claims.keyPending?.askDevices == true)
        XCTAssertEqual("Ask Alex's devices or an admin to confirm this phone.",
                       ClaimStrings.keyAskDevices(shell.claims.keyPending?.personName ?? ""))
        XCTAssertFalse(keys.keyLost(at: server), "a first key that needs a yes is not a lost key")
        XCTAssertNil(keys.startedOverID(for: server), "started over by itself")

        let out = await shell.claims.askForKey()
        XCTAssertEqual(.asked, out)
        XCTAssertEqual("device_key", body("POST \(asks)")?["kind"] as? String)
        XCTAssertNil(keys.deviceKey(for: server), "the ask's key became active before the yes")
        XCTAssertEqual("pending-key-CCCCCCCCCCCCCCCC", keys.pendingKey(for: server))
        XCTAssertNil(shell.claims.keyPending, "the notice stays while its own ask is out")
        XCTAssertEqual(ClaimStrings.keyWaiting, shell.claims.ask.map(ClaimStrings.keyLine))

        // Any other call carries no key at all meanwhile.
        _ = try? await shell.container.client.raw(method: "GET", path: "/api/chat/threads")
        XCTAssertEqual([nil], house.keys("GET /api/chat/threads"))

        await shell.claims.poll()
        XCTAssertEqual("pending", shell.claims.ask?.status)
        await shell.claims.poll()
        XCTAssertEqual("approved", shell.claims.ask?.status)
        // The ask's reads presented the ask's key.
        XCTAssertEqual(["pending-key-CCCCCCCCCCCCCCCC", "pending-key-CCCCCCCCCCCCCCCC"], house.keys("GET \(one)"))
        XCTAssertEqual("pending-key-CCCCCCCCCCCCCCCC", keys.deviceKey(for: server), "the yes did not make it active")
        XCTAssertNil(keys.pendingKey(for: server))
        XCTAssertEqual(ClaimStrings.keyConfirmed, shell.claims.ask.map(ClaimStrings.keyLine))
    }

    /// A lost key: the id and key stay; the notice says so and points to an
    /// admin when no device of theirs can say yes.
    /// A device-key ask the house refuses says the house's sentence.
    func testADeviceKeyAskRefusalIsSaid() async {
        let house = House()
        house.on("POST /api/devices/register", .json(#"{"device_id":"ios-1","name":"iPhone","owner_person_id":null,"shared_screen":false,"device_key":null,"device_key_ok":false,"device_key_pending":{"reason":"lost","person_id":null,"person_name":null,"has_chats":true,"via":["admin"],"approval":{"available":false},"request":null}}"#))
        house.on("POST \(asks)", .json(#"{"detail":"too many asks from this phone: try again in an hour","code":"too_many_requests"}"#, status: 429))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        await shell.register()
        let out = await shell.claims.askForKey()
        XCTAssertEqual(.refused("too many asks from this phone: try again in an hour"), out)
        XCTAssertEqual("too many asks from this phone: try again in an hour", shell.claims.answerNote)
    }

    func testALostKeyWithoutApproverPointsToAnAdmin() async {
        let house = House()
        house.on("POST /api/devices/register", .json(#"{"device_id":"ios-1","name":"iPhone","owner_person_id":null,"shared_screen":false,"device_key":null,"device_key_ok":false,"device_key_pending":{"reason":"lost","person_id":null,"person_name":null,"has_chats":true,"via":["admin"],"approval":{"available":false},"request":null}}"#))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        await shell.register()
        XCTAssertEqual("lost", shell.claims.keyPending?.reason)
        XCTAssertEqual(false, shell.claims.keyPending?.askDevices)
        XCTAssertEqual("device-key-AAAAAAAAAAAA", shell.container.deviceKeys.deviceKey(for: server))
        XCTAssertNil(shell.container.deviceKeys.startedOverID(for: server))
        XCTAssertTrue(shell.container.deviceKeys.keyLost(at: server))
    }

    /// `device_key_ok: false`: the request is offered; "Start fresh" only
    /// when `via` holds "new_id" (nothing hangs on this id).
    func testALostKeyOffersTheRequestAndStartFreshOnlyForANewID() async {
        let lost = #"{"device_id":"ios-1","name":"iPhone","owner_person_id":null,"shared_screen":false,"device_key":null,"device_key_ok":false,"device_key_pending":{"reason":"lost","person_id":null,"person_name":null,"has_chats":VIA_CHATS,"via":VIA,"approval":{"available":false},"request":null}}"#
        for (via, chats, fresh) in [(#"["admin"]"#, "true", false), (#"["admin","new_id"]"#, "false", true)] {
            let house = House()
            house.on("POST /api/devices/register", .json(lost.replacingOccurrences(of: "VIA_CHATS", with: chats)
                .replacingOccurrences(of: "VIA", with: via)))
            let (shell, _) = shell(house)
            await shell.register()
            XCTAssertTrue(shell.needsAdminToReconnect)
            XCTAssertTrue(shell.claims.keyRequestOffered, "the request is the way back (\(via))")
            XCTAssertEqual(fresh, shell.startFreshOffered, "start fresh with via \(via)")
            shell.claims.keyNoticeDismissed = true
            XCTAssertTrue(shell.claims.keyRequestOffered, "Settings still offers it once the notice is dismissed")
            shell.stop()
        }
    }

    // MARK: - "Who's using this phone?"

    func testWhoSeesTheCard() {
        XCTAssertTrue(whoIsUsingShows(paired: true, hasOwner: false, sharedScreen: false, roomMode: false,
                                      snoozed: false, hasDeviceID: true))
        XCTAssertFalse(whoIsUsingShows(paired: false, hasOwner: false, sharedScreen: false, roomMode: false,
                                       snoozed: false, hasDeviceID: true), "a guest")
        XCTAssertFalse(whoIsUsingShows(paired: true, hasOwner: true, sharedScreen: false, roomMode: false,
                                       snoozed: false, hasDeviceID: true), "someone's phone")
        XCTAssertFalse(whoIsUsingShows(paired: true, hasOwner: false, sharedScreen: true, roomMode: false,
                                       snoozed: false, hasDeviceID: true), "a shared screen")
        XCTAssertFalse(whoIsUsingShows(paired: true, hasOwner: false, sharedScreen: false, roomMode: true,
                                       snoozed: false, hasDeviceID: true), "a room")
        XCTAssertFalse(whoIsUsingShows(paired: true, hasOwner: false, sharedScreen: false, roomMode: false,
                                       snoozed: true, hasDeviceID: true), "not now")
    }

    /// "Not now" hides it 7 days, kept on the phone; then it asks again.
    func testNotNowHidesTheCardForSevenDays() {
        let house = House()
        let (shell, _) = shell(house)
        defer { shell.stop() }
        final class Clock: @unchecked Sendable { var now = Date(timeIntervalSince1970: 1_800_000_000) }
        let clock = Clock()
        shell.claims.now = { clock.now }
        XCTAssertTrue(shell.claims.whoIsUsingVisible)
        shell.claims.notNow()
        XCTAssertFalse(shell.claims.whoIsUsingVisible)
        clock.now = clock.now.addingTimeInterval(6 * 24 * 3600)
        XCTAssertFalse(shell.claims.whoIsUsingVisible)
        clock.now = clock.now.addingTimeInterval(1 * 24 * 3600 + 1)
        XCTAssertTrue(shell.claims.whoIsUsingVisible)
        // Kept on the phone: a second book over the same place sees it.
        let place = SavedStateBox()
        WhoSnoozeBook(place: place).snooze(server: server, nowMs: 1000)
        XCTAssertTrue(WhoSnoozeBook(place: place).snoozed(server: server + "/", nowMs: 2000))
    }

    /// After "This is not me"'s refresh, the card is what Home shows: the
    /// previous owner's "Not now" goes with them.
    func testNotMeBringsTheCardBack() async {
        let house = House()
        house.on("PUT /api/devices/ios-1/person", .json(#"{"device_id":"ios-1","name":"iPhone","owner_person_id":null,"refresh":"full","admin_ended":true}"#))
        house.on("POST /api/devices/register", .json(#"{"device_id":"ios-1","name":"iPhone","owner_person_id":null,"shared_screen":false,"device_key_ok":true}"#))
        let (shell, _) = shell(house, owner: DeviceOwner(id: 3, name: "Alex"))
        defer { shell.stop() }
        shell.claims.notNow()
        XCTAssertFalse(shell.claims.whoIsUsingVisible)
        let out = await claimHere(shell, personID: nil)
        XCTAssertTrue(out.ok)
        XCTAssertTrue(shell.claims.whoIsUsingVisible, "the card did not come back after not me")
        XCTAssertEqual(1, house.count("POST /api/devices/register"), "refresh: full ran a second refresh")
    }

    /// devcore check 2026-11-30: the card is on screen before the owner
    /// moves (its `.task` already ran), so after "This is not me" it came
    /// back with no names to pick. The names are read again when the owner
    /// moves.
    func testNotMeReadsThePeopleAgainForTheCardThatComesBack() async {
        let house = House()
        house.on("PUT /api/devices/ios-1/person", .json(#"{"device_id":"ios-1","name":"iPhone","owner_person_id":null,"refresh":"full"}"#))
        house.on("POST /api/devices/register", .json(#"{"device_id":"ios-1","name":"iPhone","owner_person_id":null,"shared_screen":false,"device_key_ok":true}"#))
        house.on("GET /api/people", .json(#"[{"id":3,"name":"Alex"},{"id":7,"name":"Sam"}]"#))
        let (shell, _) = shell(house, owner: DeviceOwner(id: 3, name: "Alex"))
        defer { shell.stop() }
        await shell.claims.loadPeople()
        XCTAssertEqual(["Alex", "Sam"], shell.claims.people?.map(\.name))
        let out = await claimHere(shell, personID: nil)
        XCTAssertTrue(out.ok)
        XCTAssertTrue(shell.claims.whoIsUsingVisible)
        for _ in 0..<200 where shell.claims.people == nil || house.count("GET /api/people") < 2 {
            try? await Task.sleep(for: .milliseconds(10))
        }
        XCTAssertEqual(2, house.count("GET /api/people"), "the names were not read again")
        XCTAssertEqual(["Alex", "Sam"], shell.claims.people?.map(\.name), "the card came back with nobody to pick")
    }

    /// Main's MEDIUM: the card never shows (or claims) another house's
    /// people: a roster read at A is not A's at B, and A's ids are never
    /// claimed at B.
    func testTheCardNeverShowsOrClaimsAnotherHousesPeople() async {
        let house = House()
        house.on("GET /api/people", .json(#"[{"id":3,"name":"Alex"},{"id":7,"name":"Sam"}]"#))
        house.on("PUT /api/devices/ios-1/person", .json(#"{"device_id":"ios-1","name":"iPhone","owner_person_id":7}"#))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        await shell.claims.loadPeople()
        XCTAssertEqual(["Alex", "Sam"], shell.claims.people?.map(\.name))
        shell.container.store.trustServer(otherServer, identity: TestIdentity.real.pin)
        XCTAssertTrue(shell.container.store.setServerURL(otherServer))
        XCTAssertNil(shell.claims.people, "house A's people shown at house B")
        await shell.claims.pick(Self.sam)
        XCTAssertEqual(0, house.count("PUT /api/devices/ios-1/person"), "A's person id claimed at B")
    }

    /// A claim answer that says `refresh: full` on a phone this app thought
    /// was nobody's runs that one refresh, and no second.
    func testARefreshFullAnswerRunsOneRefresh() async {
        let house = House()
        house.on("PUT /api/devices/ios-1/person", .json(#"{"device_id":"ios-1","name":"iPhone","owner_person_id":7,"owner_person_name":"Sam","claim_key":"sam-claim-BBBBBBBB","refresh":"full","admin_ended":true}"#))
        house.on("POST /api/devices/register", .json(#"{"device_id":"ios-1","name":"iPhone","owner_person_id":7,"owner_person_name":"Sam","shared_screen":false,"device_key_ok":true}"#))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        let epoch = shell.rebuildEpoch
        let out = await claimHere(shell, personID: 7)
        XCTAssertTrue(out.ok)
        XCTAssertEqual(epoch + 1, shell.rebuildEpoch)
        XCTAssertNil(shell.clearingText)
        // The echo of the change names the owner the phone holds: nothing more.
        shell.deviceOwnerEventArrived(StateEvent(type: "device_owner_changed",
            frame: #"{"type":"device_owner_changed","device_id":"ios-1","owner_person_id":7}"#))
        for _ in 0..<20 { try? await Task.sleep(for: .milliseconds(10)) }
        XCTAssertEqual(epoch + 1, shell.rebuildEpoch, "a second refresh ran")
    }

    func testSomeoneNewWaitsForAnAdminAndANameTakenOffersThePeople() async {
        let house = House()
        house.on("POST \(asks)",
                 .json(#"{"detail":"There's already a Sam. Is that you?","code":"person_exists","people":[{"id":7,"name":"Sam"}]}"#, status: 409),
                 .json(#"{"id":"cr_dddddddddddddddddddddddd","kind":"new_person","person_id":null,"status":"pending","collected":false,"expires_at":"2099-01-01T00:00:00+00:00","match_code":"1111","proposed_name":"Kim"}"#, status: 201))
        house.on("GET /api/devices/ios-1/claim-requests/cr_dddddddddddddddddddddddd",
                 .json(#"{"id":"cr_dddddddddddddddddddddddd","kind":"new_person","person_id":null,"status":"pending","match_code":"1111","proposed_name":"Kim"}"#))
        let (shell, _) = shell(house)
        defer { shell.stop() }
        shell.claims.pollInterval = .seconds(60)
        let first = await shell.claims.addNew("Sam")
        XCTAssertFalse(first)
        XCTAssertEqual("There's already a Sam. Is that you?", shell.claims.cardDuplicate?.detail)
        XCTAssertEqual([7], shell.claims.cardDuplicate?.people.map(\.id))
        XCTAssertEqual("That's me (Sam)", ClaimStrings.thatsMe("Sam"))
        let second = await shell.claims.addNew("  Kim ")
        XCTAssertTrue(second)
        XCTAssertEqual("new_person", body("POST \(asks)")?["kind"] as? String)
        XCTAssertEqual("Kim", body("POST \(asks)")?["name"] as? String)
        XCTAssertEqual("Welcome, Kim! Waiting for an admin to say yes.", shell.claims.ask.map(ClaimStrings.line))
        XCTAssertTrue(shell.claims.whoIsUsingVisible)
    }

    /// "New people can add themselves" on: the house answers with the claim at
    /// once, which is stored as after "This is me".
    func testSomeoneNewWithSelfAddOnFollowsTheHouse() async {
        let house = House()
        house.on("POST \(asks)", .json(#"{"id":"cr_eeeeeeeeeeeeeeeeeeeeeeee","kind":"new_person","person_id":9,"status":"approved","collected":true,"expires_at":"2026-11-30T03:10:00+00:00","match_code":"2222","proposed_name":"Kim","claim_key":"kim-claim-DDDDDDDD","device":{"device_id":"ios-1","name":"iPhone","owner_person_id":9,"owner_person_name":"Kim","owner_claimed_at":"2026-11-30T03:10:00+00:00","claim_key":"kim-claim-DDDDDDDD"}}"#, status: 201))
        let (shell, book) = shell(house)
        defer { shell.stop() }
        let added = await shell.claims.addNew("Kim")
        XCTAssertTrue(added)
        XCTAssertEqual(9, book.deviceOwner(for: server)?.id)
        XCTAssertEqual("kim-claim-DDDDDDDD", book.claimKey(for: server))
        XCTAssertEqual("This phone is Kim's now.", shell.claims.ask.map(ClaimStrings.line))
        XCTAssertEqual(0, house.count("GET /api/devices/ios-1/claim-requests/cr_eeeeeeeeeeeeeeeeeeeeeeee"))
    }

    // MARK: - People → the person → Devices

    func testThePersonsDevicesSayHowEachWasLinked() async {
        let house = House()
        house.on("GET /api/people/3/devices", .json(#"[{"device_id":"ios-1","name":"iPhone","platform":"ios","kind":"iPhone","last_seen_at":null,"linked_at":"2026-11-30T03:10:00+00:00","linked_by":"approval","approved_by_name":"Pixel 8","approved_by_admin":false,"approved_at":"2026-11-30T03:10:00.123456+00:00","has_device_key":true,"this_device":true},{"device_id":"b-1","name":"Kitchen browser","kind":"browser","linked_by":"admin"}]"#))
        house.on("GET /api/people/4/devices", .json(#"{"detail":"only one of Sam's own phones or browsers, or an admin, can see or answer this","code":"claim_not_approver"}"#, status: 403))
        let (shell, _) = shell(house, owner: DeviceOwner(id: 3, name: "Alex"))
        defer { shell.stop() }
        let rows = await shell.claims.devices(of: 3)
        XCTAssertEqual(2, rows?.count)
        XCTAssertEqual(true, rows?.first?.thisDevice)
        let date = ClaimStrings.date("2026-11-30T03:10:00.123456+00:00")
        XCTAssertEqual("linked by approval from Pixel 8 on \(date)", rows?.first?.how)
        XCTAssertFalse(date.contains("2026-11-30T"), "the date was not read")
        XCTAssertEqual("linked by an admin", rows?.last?.how)
        XCTAssertEqual(["device-key-AAAAAAAAAAAA"], house.keys("GET /api/people/3/devices"))
        let refused = await shell.claims.devices(of: 4)
        XCTAssertNil(refused, "a 403 drew a list")
    }

    // MARK: - the routes that carry the device key

    func testClaimApprovalsRoutesCarryTheDeviceKey() {
        XCTAssertTrue(DeviceKeyRoutes.carries("/api/people/3/claim-requests"))
        XCTAssertTrue(DeviceKeyRoutes.carries("/api/people/3/devices"))
        XCTAssertTrue(DeviceKeyRoutes.carries("/api/claim-requests/cr_1/answer"))
        XCTAssertTrue(DeviceKeyRoutes.carries("/api/devices/ios-1/claim-requests/cr_1"))
        XCTAssertFalse(DeviceKeyRoutes.carries("/api/people/3/devices/x"))
        XCTAssertFalse(DeviceKeyRoutes.carries("/api/people/self-add"))
        XCTAssertFalse(DeviceKeyRoutes.carries("/api/claim-requestsx"))
    }

    // MARK: - the cat

    func testReduceMotionStillsTheCat() {
        XCTAssertFalse(WhoCatMotion(reduceMotion: true).animates)
        XCTAssertTrue(WhoCatMotion(reduceMotion: false).animates)
    }

    func testTheCatMovesNowAndThenNeverInALoop() {
        for u in stride(from: 0.0, through: 1.0, by: 0.1) {
            XCTAssertTrue((6.0...15.0).contains(WhoCatMotion.nextGap(u)))
        }
        XCTAssertFalse(WhoCatMotion.round(first: true, pick: 0).isEmpty)
        for u in stride(from: 0.0, to: 1.0, by: 0.1) {
            let moves = WhoCatMotion.round(first: false, pick: u)
            XCTAssertTrue((1...2).contains(moves.count))
        }
    }
}
