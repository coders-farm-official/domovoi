import Foundation
import XCTest
@testable import DomovoiKit

/// An admin prompt in place of a dead end (1.5.1, core-0204 / core-0205):
/// "this is me" refused with "only that phone or browser itself, or an
/// admin, can change whose it is" offers "Sign in as admin" and claims again
/// once signed in; a lost or unreadable key, and a too-old app, are said in
/// their own words.
@MainActor
final class ClaimAdminPromptTests: XCTestCase {

    private let server = "http://192.168.1.20:6369"
    private let keyed403 = #"{"detail":"only that phone or browser itself, or an admin, can change whose it is"}"#

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    // MARK: - the rig

    private final class House: @unchecked Sendable {
        private let lock = NSLock()
        private var routes: [String: [StubURLProtocol.Answer]] = [:]
        private var _seen: [String] = []
        private var _headers: [String: [[String: String]]] = [:]

        func on(_ line: String, _ answers: StubURLProtocol.Answer...) {
            lock.lock(); routes[line] = answers; lock.unlock()
        }

        func count(_ line: String) -> Int { lock.lock(); defer { lock.unlock() }; return _seen.filter { $0 == line }.count }
        func headers(_ line: String) -> [[String: String]] { lock.lock(); defer { lock.unlock() }; return _headers[line] ?? [] }

        func install() {
            StubURLProtocol.dispatch { [self] request in
                guard let url = request.url,
                      let parts = URLComponents(url: url, resolvingAgainstBaseURL: false)
                else { return .json("{}", status: 404) }
                let line = "\(request.httpMethod ?? "GET") \(parts.path)"
                if line == "GET /api/health" {
                    let challenge = parts.queryItems?.first { $0.name == "challenge" }?.value
                    return .json((try? TestIdentity.real.healthBody(challenge: challenge)) ?? "{}")
                }
                lock.lock()
                defer { lock.unlock() }
                _seen.append(line)
                var sent: [String: String] = [:]
                for name in [deviceKeyHeader, "Authorization"] {
                    if let value = request.value(forHTTPHeaderField: name) { sent[name] = value }
                }
                _headers[line, default: []].append(sent)
                guard var queue = routes[line], !queue.isEmpty else { return .json("{}", status: 404) }
                let answer = queue[0]
                if queue.count > 1 { queue.removeFirst(); routes[line] = queue }
                return answer
            }
        }
    }

    private func shell(_ house: House, deviceKey: String? = "device-key-AAAAAAAAAAAA") -> ShellModel {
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
            deviceSelf: { DeviceSelf(deviceID: "ios-1", name: "iPhone", userAgent: "ua") },
            listeners: PlayerListenerStore(place: SavedStateBox()),
            owners: book,
            serverAnsweredAtStart: true
        )
        if let deviceKey { container.deviceKeys.rememberDeviceKey(deviceKey, for: server) }
        model.ownersChanged()
        model.sharedScreenAnswered(false)
        model.claims.pollInterval = .milliseconds(20)
        model.claims.waitingRereadInterval = .seconds(600)
        return model
    }

    private static let sam = Person(id: 7, name: "Sam")
    private static let samRow = #"{"device_id":"ios-1","name":"iPhone","owner_person_id":7,"owner_person_name":"Sam","claim_key":"sam-claim-BBBBBBBB"}"#

    // MARK: - the owner's refusal, with the admin sign-in in place

    /// The owner's screen (core-0204): the keyed-device 403 offers "Sign in
    /// as admin"; signed out, that opens the sign-in and the claim goes
    /// again, as the admin, once it lands. The first claim carried this
    /// phone's device key (item 2: the app always sends the key it holds).
    func testTheKeyedRefusalOffersTheAdminSignInAndClaimsAgainOnceSignedIn() async {
        let house = House()
        house.on("PUT /api/devices/ios-1/person", .json(keyed403, status: 403), .json(Self.samRow))
        house.on("POST /api/auth/login", .json(#"{"token":"tok-AAAAAAAAAAAAAAAA","idle_timeout_min":60}"#))
        let shell = shell(house)
        defer { shell.stop() }
        let model = PeopleThisPhoneModel(shell: shell)
        model.show(Self.sam)

        model.press(Self.sam, claim: true)
        let refused = await awayEventually(8) { model.refused != nil && !model.busy }
        XCTAssertTrue(refused)
        XCTAssertEqual(.notThisDevice, model.refused?.refusal)
        XCTAssertEqual(.signInAsAdmin, model.refusalHelp)
        XCTAssertNil(model.offer(for: Self.sam), "not another device's person: no ask")
        XCTAssertEqual("device-key-AAAAAAAAAAAA", house.headers("PUT /api/devices/ios-1/person").first?[deviceKeyHeader],
                       "the claim went with this phone's device key")

        // Signed out: nothing goes yet; it waits for the sign-in.
        model.retryAsAdmin(Self.sam)
        let pending = await awayEventually(8) { shell.claims.adminRetryPending }
        XCTAssertTrue(pending)
        XCTAssertEqual(1, house.count("PUT /api/devices/ios-1/person"))

        let signed = await shell.container.admin.signIn(password: "pw", label: "phone: iPhone")
        XCTAssertEqual(.ok, signed)
        shell.admin.refresh()
        let again = await awayEventually(8) { house.count("PUT /api/devices/ios-1/person") == 2 }
        XCTAssertTrue(again, "the claim was not done again after the sign-in")
        XCTAssertEqual("Bearer tok-AAAAAAAAAAAAAAAA",
                       house.headers("PUT /api/devices/ios-1/person").last?["Authorization"])
        XCTAssertFalse(shell.claims.adminRetryPending)
        let cleared = await awayEventually(8) { model.refused == nil }
        XCTAssertTrue(cleared)
    }

    /// The house's answer since 83ec2ddf2: `device_key_missing` with
    /// `update_app` says "Update the Domovoi app to do this.", not the
    /// house's paragraph, and the admin sign-in still claims again.
    func testDeviceKeyMissingFromAPhoneSaysUpdateTheApp() async {
        let house = House()
        house.on("PUT /api/devices/ios-1/person", .json(Self.keyMissing(updateApp: true), status: 403))
        let shell = shell(house)
        defer { shell.stop() }
        let model = PeopleThisPhoneModel(shell: shell)
        model.show(Self.sam)
        model.press(Self.sam, claim: true)
        let refused = await awayEventually(8) { model.refused != nil && !model.busy }
        XCTAssertTrue(refused)
        XCTAssertEqual(.keyMissing, model.refused?.refusal)
        XCTAssertEqual(ClaimCodes.deviceKeyMissing, model.refused?.code)
        XCTAssertTrue(model.refused?.updateApp == true)
        XCTAssertEqual(.updateApp, model.refusalHelp)
        XCTAssertTrue(model.offersAdminSignIn)
    }

    /// The same refusal without `update_app` (the house thinks it is a
    /// browser): the house's detail and the admin sign-in.
    func testDeviceKeyMissingWithoutUpdateAppOffersTheAdmin() async {
        let house = House()
        house.on("PUT /api/devices/ios-1/person", .json(Self.keyMissing(updateApp: false), status: 403))
        let shell = shell(house)
        defer { shell.stop() }
        let model = PeopleThisPhoneModel(shell: shell)
        model.show(Self.sam)
        model.press(Self.sam, claim: true)
        let refused = await awayEventually(8) { model.refused != nil && !model.busy }
        XCTAssertTrue(refused)
        XCTAssertEqual(.signInAsAdmin, model.refusalHelp)
        XCTAssertEqual("This browser didn't send its key.", model.refused?.message, "the house's detail, as is")
    }

    /// The Who's-using card: `update_app` is said, with the admin offer.
    func testTheWhoIsUsingCardSaysUpdateTheAppWithTheAdminOffer() async {
        let house = House()
        house.on("GET /api/people", .json(#"[{"id":7,"name":"Sam"}]"#))
        house.on("PUT /api/devices/ios-1/person", .json(Self.keyMissing(updateApp: true), status: 403))
        let shell = shell(house)
        defer { shell.stop() }
        await shell.claims.loadPeople()
        await shell.claims.pick(Self.sam)
        XCTAssertEqual(
            ClaimOffer(personID: 7, personName: "Sam", detail: ClaimHelpStrings.updateApp, approvalAvailable: false),
            shell.claims.cardOffer
        )
    }

    private static func keyMissing(updateApp: Bool) -> String {
        let detail = updateApp
            ? "This app didn't send the key that proves it's this phone. Update the Domovoi app and try again."
            : "This browser didn't send its key."
        return #"{"detail":"\#(detail)","code":"device_key_missing","update_app":\#(updateApp)}"#
    }

    /// A phone whose key the house said it doesn't know (`device_key_ok:
    /// false`) is told so, not the generic sentence.
    func testALostKeyIsSaidInItsOwnWords() async {
        let house = House()
        house.on("PUT /api/devices/ios-1/person", .json(keyed403, status: 403))
        let shell = shell(house)
        defer { shell.stop() }
        shell.container.deviceKeys.setKeyLost(true, at: server)
        let model = PeopleThisPhoneModel(shell: shell)
        model.show(Self.sam)
        model.press(Self.sam, claim: true)
        let refused = await awayEventually(8) { model.refused != nil && !model.busy }
        XCTAssertTrue(refused)
        XCTAssertEqual(.keyLost, model.refusalHelp)
    }

    /// The "Who's using this phone?" card: the same refusal becomes the
    /// offer, with no ask (only the admin sign-in).
    func testTheWhoIsUsingCardOffersTheAdminSignIn() async {
        let house = House()
        house.on("GET /api/people", .json(#"[{"id":7,"name":"Sam"}]"#))
        house.on("PUT /api/devices/ios-1/person", .json(keyed403, status: 403))
        let shell = shell(house)
        defer { shell.stop() }
        await shell.claims.loadPeople()
        await shell.claims.pick(Self.sam)
        XCTAssertEqual(
            ClaimOffer(personID: 7, personName: "Sam", detail: "only that phone or browser itself, or an admin, can change whose it is",
                       approvalAvailable: false),
            shell.claims.cardOffer
        )
    }

    // MARK: - the rules

    /// `device_key_missing` is its own refusal, read by its code.
    func testDeviceKeyMissingIsReadByItsCode() {
        XCTAssertEqual(.keyMissing, claimRefusal(status: 403, detail: "anything", code: ClaimCodes.deviceKeyMissing))
        XCTAssertEqual(.notThisDevice, claimRefusal(status: 403, detail: "only that phone or browser itself, or an admin, can change whose it is"),
                       "an older house's sentence, with no code, as before")
    }

    func testWhatARefusalOffers() {
        func help(
            _ refusal: ClaimRefusal?, code: String? = nil, update: Bool = false, key: DeviceKeyVault.Read = .key("k"),
            lost: Bool = false, admin: Bool = true
        ) -> ClaimRefusalHelp? {
            claimRefusalHelp(refusal: refusal, code: code, updateApp: update, keyHolding: key, keyLost: lost,
                             adminOffered: admin)
        }
        // The keyed-device refusal.
        XCTAssertEqual(.signInAsAdmin, help(.notThisDevice))
        XCTAssertNil(help(.notThisDevice, admin: false), "a phone that can't sign in as admin: the refusal only")
        XCTAssertEqual(.keyUnreadable, help(.notThisDevice, key: .failed), "the Keychain didn't answer: never 'lost'")
        XCTAssertEqual(.keyUnreadable, help(.notThisDevice, key: .failed, lost: true))
        XCTAssertEqual(.keyLost, help(.notThisDevice, lost: true))
        XCTAssertEqual(.keyLost, help(.notThisDevice, lost: true, admin: false))
        // No key held for the house (the Keychain answered, empty): lost, as
        // Android's `!keyHeld`, whatever the house's `update_app` says, as
        // this is a current app whose key was wiped (Main's review, item 2).
        XCTAssertEqual(.keyLost, help(.notThisDevice, key: .none))
        XCTAssertEqual(.keyLost, help(.keyMissing, update: true, key: .none),
                       "an empty Keychain is not an old app: never 'update the app'")
        XCTAssertEqual(.keyLost, help(.keyMissing, update: true, key: .none, admin: false))
        // `device_key_missing` (server 83ec2ddf2): what the app knows about
        // its own key first, then the house's `update_app`.
        XCTAssertEqual(.updateApp, help(.keyMissing, update: true))
        XCTAssertEqual(.updateApp, help(.keyMissing, update: true, admin: false),
                       "the words even where this phone can't sign in as admin")
        XCTAssertEqual(.keyUnreadable, help(.keyMissing, update: true, key: .failed),
                       "the Keychain didn't answer: never 'update the app'")
        XCTAssertEqual(.keyLost, help(.keyMissing, update: true, lost: true))
        XCTAssertEqual(.keyLost, help(.keyMissing, update: false, lost: true))
        XCTAssertEqual(.signInAsAdmin, help(.keyMissing, update: false), "a browser's: the detail and the admin")
        XCTAssertNil(help(.keyMissing, update: false, admin: false), "the house's detail only")
        XCTAssertEqual(.signInAsAdmin, help(.notThisDevice, update: true),
                       "update_app means something only with device_key_missing")
        // An older code for the same thing, still read.
        XCTAssertEqual(.updateApp, help(.other, code: "app_update_required"))
        XCTAssertEqual(.updateApp, help(.notThisDevice, code: "client_update_required", key: .failed))
        // An admin's own refusals.
        // Every refusal an admin gets past, as Android's `claimAdminFixes`:
        // another device's person and a key that needs a yes included.
        for fixable: ClaimRefusal in [.needsAdmin, .cantProve, .takenByAnother, .needsApproval] {
            XCTAssertEqual(.signInAsAdmin, help(fixable), "\(fixable)")
            XCTAssertNil(help(fixable, admin: false), "\(fixable): no admin sign-in here")
        }
        // Nothing an admin changes.
        for other: ClaimRefusal? in [.sharedScreen, .gone, .other, nil] {
            XCTAssertNil(help(other), "\(String(describing: other))")
        }
    }

    func testTheClearOffersTheAdminSignInWhereThePhoneHasIt() {
        let now: Int64 = 1_764_700_000_000
        guard case .notHere(_, _, let offers) = clearCheck(
            personID: 7, name: "Sam", owner: nil, shared: false, keyHeld: false, nowMs: now, adminOffered: true
        ) else { return XCTFail("allowed") }
        XCTAssertEqual([.thisIsMe, .signInAsAdmin, .openDashboard], offers)
        guard case .notHere(_, _, let without) = clearCheck(
            personID: 7, name: "Sam", owner: nil, shared: false, keyHeld: false, nowMs: now
        ) else { return XCTFail("allowed") }
        XCTAssertEqual([.thisIsMe, .openDashboard], without, "Android's offers, unchanged")
        guard case .notHere(_, _, let shared) = clearCheck(
            personID: 7, name: "Sam", owner: nil, shared: true, keyHeld: false, nowMs: now, adminOffered: true
        ) else { return XCTFail("allowed") }
        XCTAssertEqual([.openDashboard], shared)
    }

    /// The admin clear goes only to the house its ask was worked out for
    /// (Main's review, item 3; Android's `requireSameServer`).
    func testAnAdminCallGoesOnlyToTheServerItWasAskedFor() {
        XCTAssertNoThrow(try requireSameServer(server, server))
        XCTAssertNoThrow(try requireSameServer(server + "/", server), "the same server, however spelled")
        XCTAssertThrowsError(try requireSameServer("http://192.168.1.21:6369", server)) {
            XCTAssertEqual(.unreachable(DomovoiClient.serverChanged), $0 as? DomovoiError)
        }
        XCTAssertThrowsError(try requireSameServer("", ""), "no server: nothing is sent")
    }

    /// A refused action waits for the sign-in at its own house, and not for
    /// ever.
    func testARetryIsOnlyForItsHouseAndNotForEver() {
        let retry = AdminRetry(server: server, askedAtMs: 1_000, run: {})
        XCTAssertTrue(retry.due(server: server, nowMs: 1_000 + AdminRetry.ttlMs))
        XCTAssertFalse(retry.due(server: "http://192.168.1.21:6369", nowMs: 2_000))
        XCTAssertFalse(retry.due(server: server, nowMs: 1_001 + AdminRetry.ttlMs))
    }
}
