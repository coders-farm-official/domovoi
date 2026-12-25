import XCTest
@testable import DomovoiKit

/// `api_features` (core PR #294): a house that lists a name has said how it
/// answers, so the phone does not probe; a house with no list is probed as
/// before. Three houses throughout: the list has the flag, the list lacks it,
/// no list.
@MainActor
final class HouseFeaturesTests: XCTestCase {

    private let server = "http://192.168.1.20:6369"
    private let other = "http://192.168.1.99:6369"

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    private final class House: Sendable {
        let answers = Shared<[String: (status: Int, body: String)]>([:])
        let asked = Shared<[String]>([])
        func on(_ line: String, _ body: String = "{}", status: Int = 200) { answers.mutate { $0[line] = (status, body) } }
        func lines(_ prefix: String) -> [String] { asked.current.filter { $0.hasPrefix(prefix) } }

        func install() {
            StubURLProtocol.dispatch { [self] request in
                guard let url = request.url, let parts = URLComponents(url: url, resolvingAgainstBaseURL: false)
                else { return .json("{}", status: 404) }
                if parts.path == "/api/health" {
                    let challenge = (parts.queryItems ?? []).first { $0.name == "challenge" }?.value
                    return .json((try? TestIdentity.real.healthBody(challenge: challenge)) ?? "{}")
                }
                let method = request.httpMethod ?? "GET"
                let line = parts.query.map { "\(method) \(parts.path)?\($0)" } ?? "\(method) \(parts.path)"
                asked.mutate { $0.append(line) }
                let all = answers.current
                if let a = all[line] ?? all["\(method) \(parts.path)"] { return .json(a.body, status: a.status) }
                return .json("{}")
            }
        }
    }

    private func container(_ house: House) -> AppContainer {
        house.install()
        let store = InMemoryShellStore(serverURL: server, token: "household-abc")
        store.trustServer(server, identity: TestIdentity.real.pin)
        store.trustServer(other, identity: TestIdentity.real.pin)
        return AppContainer(
            store: store,
            vault: TokenVault(items: InMemoryKeychain()),
            lock: HouseholdLock(),
            clock: { 0 },
            configuration: StubURLProtocol.session(timeout: 2)
        )
    }

    private func settle(_ what: String, file: StaticString = #filePath, line: UInt = #line,
                        _ done: @MainActor () -> Bool) async {
        await settleOnWall(done, what, file: file, line: line)
    }

    private let picture = String(repeating: "x", count: 200)
    private let face = FaceRow(faceID: 42, libraryID: "core:pictures", relPath: "a.jpg", kind: "image", box: [0.2, 0.2, 0.2, 0.2])
    private static let page = #"{"items":[{"id":7,"library_id":"core:pictures","path":"a.jpg","kind":"image","taken_at":"2024-07-04T12:00:00Z"}],"has_more":false,"next_cursor":null}"#
    private static let understanding = #"{"settings":{"enabled":false},"progress":{"photos":{"total":3}}}"#

    /// The house is an old one for the probes: face 0 is a 404, `sort` ignored.
    private func old(_ house: House) {
        house.on("GET /api/faces/face/0/thumb", #"{"detail":"Not Found"}"#, status: 404)
        house.on("GET /api/faces/suggestions", #"{"detail":"Not Found"}"#, status: 404)
        house.on("GET /api/photos/timeline?limit=1&sort=probe", Self.page)
    }

    private func newer(_ house: House) {
        house.on("GET /api/faces/face/0/thumb", #"{"detail":[{"msg":"x"}]}"#, status: 422)
        house.on("GET /api/photos/timeline?limit=1&sort=probe", #"{"detail":[{"msg":"bad sort"}]}"#, status: 422)
    }

    private func timelineLines(_ house: House) -> [String] {
        house.lines("GET /api/photos/timeline").filter { !$0.contains("sort=probe") }
    }

    // MARK: - the manifest

    func testApiFeaturesDecodesAsAListAndTheOldFeaturesMapStillDecodes() throws {
        let caps = try JSONDecoder().decode(Capabilities.self, from: Data(#"""
            {"features":{"ai":true,"x":false},"api_features":["face_thumbs","timeline_sort"]}
            """#.utf8))
        XCTAssertEqual(["face_thumbs", "timeline_sort"], caps.apiFeatures)
        XCTAssertEqual(["ai": true, "x": false], caps.features)
        XCTAssertTrue(caps.aiEnabled)
        let old = try JSONDecoder().decode(Capabilities.self, from: Data(#"{"features":{"ai":false}}"#.utf8))
        XCTAssertNil(old.apiFeatures, "no key: no list")
        XCTAssertEqual(["ai": false], old.features)
        XCTAssertFalse(old.aiEnabled)
    }

    func testAWrongTypedApiFeaturesIsNoListAndBreaksNothingElse() throws {
        for bad in [#"{"a":true}"#, #""face_thumbs""#, "7", "null", #"["a",1]"#, "true"] {
            let caps = try JSONDecoder().decode(Capabilities.self, from: Data(
                #"{"server_version":"1.6.1","features":{"ai":true},"api_features":\#(bad)}"#.utf8))
            XCTAssertNil(caps.apiFeatures, bad)
            XCTAssertEqual("1.6.1", caps.serverVersion, bad)
            XCTAssertEqual(["ai": true], caps.features, bad)
        }
        let empty = try JSONDecoder().decode(Capabilities.self, from: Data(#"{"api_features":[]}"#.utf8))
        XCTAssertEqual([], empty.apiFeatures, "an empty list is a list: nothing is answered")
    }

    func testTheFriendHousesCopyKeepsTheList() {
        let caps = Capabilities(apiFeatures: ["build_info"]).withFriendHouses(true)
        XCTAssertEqual(["build_info"], caps.apiFeatures)
        XCTAssertTrue(caps.friendHouses)
    }

    // MARK: - the store

    func testAListIsPerHouseAndAHouseSwitchDropsIt() {
        let box = Shared("http://a:6369")
        let features = HouseFeatures(server: { box.current })
        XCTAssertNil(features.has("face_thumbs"), "nothing read yet")
        features.set(["face_thumbs"], for: "http://a:6369")
        XCTAssertEqual(true, features.has("face_thumbs"))
        XCTAssertEqual(false, features.has("timeline_sort"))
        box.set("http://b:6369")
        XCTAssertNil(features.has("face_thumbs"), "another house has no list of its own yet")
        box.set("http://a:6369")
        XCTAssertNil(features.has("face_thumbs"), "and A's list did not wait for it")
        features.set(nil, for: "http://a:6369")
        XCTAssertNil(features.has("face_thumbs"), "a manifest with no list is no list")
        features.set(["x"], for: "http://a:6369")
        features.reset()
        XCTAssertNil(features.has("x"))
    }

    func testAListReadForAHouseThePhoneHasLeftIsNotAppliedToTheNewOne() {
        let box = Shared("http://b:6369")
        let features = HouseFeatures(server: { box.current })
        features.set(["face_thumbs"], for: "http://a:6369")
        XCTAssertNil(features.has("face_thumbs"))
    }

    func testTheShellFeedsTheListFromTheManifestItAlreadyFetchesAndDropsItOnASwitch() async throws {
        let house = House()
        house.on("GET /api/capabilities", #"{"server_version":"1.6.2","features":{"ai":true},"api_features":["face_thumbs"]}"#)
        let c = container(house)
        let features = c.houseFeatures
        let loaded = await Capabilities.load(using: c.client)
        XCTAssertEqual(["face_thumbs"], loaded?.apiFeatures)
        features.set(loaded?.apiFeatures, for: server)
        XCTAssertEqual(true, features.has("face_thumbs"))
        XCTAssertTrue(c.store.setServerURL(other))
        c.serverAddressChanged()
        XCTAssertNil(features.has("face_thumbs"))
    }

    // MARK: - face_thumbs

    func testFaceThumbsListedMeansNoProbeAndTheServerCrops() async {
        let house = House()
        newer(house)
        house.on("GET /api/faces/face/42/thumb", picture)
        let c = container(house)
        c.houseFeatures.set(["face_thumbs"], for: server)
        let photos = PhotosModel(container: c, sortPlace: SavedStateBox())
        let thumbs = photos.thumbs
        thumbs.settleFaceCrops()
        XCTAssertEqual(.server, thumbs.faceCrops, "settled at once")
        thumbs.wantFace(face)
        await settle("the crop") { thumbs.faceDrawn(face) }
        XCTAssertTrue(house.lines("GET /api/faces/face/0").isEmpty, "no probe")
        XCTAssertTrue(house.lines("GET /api/images").isEmpty)
    }

    func testFaceThumbsAbsentFromAListMeansNoProbeAndTheFaceIsCutOnThePhone() async {
        let house = House()
        old(house)
        house.on("GET /api/images/thumb", picture)
        let c = container(house)
        c.houseFeatures.set(["timeline_sort"], for: server)
        let photos = PhotosModel(container: c, sortPlace: SavedStateBox())
        let thumbs = photos.thumbs
        thumbs.settleFaceCrops()
        XCTAssertEqual(.local, thumbs.faceCrops)
        thumbs.wantFace(face)
        await settle("the photo's picture") { thumbs.faceDrawn(face) }
        XCTAssertTrue(house.lines("GET /api/faces").isEmpty, "no probe, no crop")
        XCTAssertEqual(1, house.lines("GET /api/images/thumb").filter { $0.hasSuffix("size=l") }.count)
    }

    func testNoListAtAnOldHouseStillProbesAndCutsOnThePhone() async {
        let house = House()
        old(house)
        house.on("GET /api/images/thumb", picture)
        let photos = PhotosModel(container: container(house), sortPlace: SavedStateBox())
        let thumbs = photos.thumbs
        thumbs.settleFaceCrops()
        XCTAssertEqual(.unknown, thumbs.faceCrops)
        await settle("the probe") { thumbs.faceCrops == .local }
        XCTAssertEqual(["GET /api/faces/face/0/thumb"], house.lines("GET /api/faces"))
    }

    func testNoListAtAMainHouseStillProbesAndTheServerCrops() async {
        let house = House()
        newer(house)
        let photos = PhotosModel(container: container(house), sortPlace: SavedStateBox())
        photos.thumbs.settleFaceCrops()
        await settle("the probe") { photos.thumbs.faceCrops == .server }
        XCTAssertEqual(["GET /api/faces/face/0/thumb"], house.lines("GET /api/faces"))
    }

    func testAHouseSwitchLetsTheNextHouseBeAskedAgain() async {
        let house = House()
        old(house)
        let c = container(house)
        c.houseFeatures.set(["face_thumbs"], for: server)
        let photos = PhotosModel(container: c, sortPlace: SavedStateBox())
        photos.thumbs.settleFaceCrops()
        XCTAssertEqual(.server, photos.thumbs.faceCrops)
        XCTAssertTrue(c.store.setServerURL(other))
        c.serverAddressChanged()
        photos.thumbs.serverChanged()
        photos.thumbs.settleFaceCrops()
        XCTAssertEqual(.unknown, photos.thumbs.faceCrops, "the new house has no list: the probe is asked")
        XCTAssertNil(c.houseFeatures.has("face_thumbs"))
    }

    // MARK: - timeline_sort

    private func sorted(_ house: House, features: [String]?) -> (AppContainer, PhotosModel) {
        house.on("GET /api/media-understanding", Self.understanding)
        house.on("GET /api/photos/timeline", Self.page)
        let c = container(house)
        if let features { c.houseFeatures.set(features, for: server) }
        let remembered = SavedStateBox()
        PhotosSortStore(place: remembered).sort = .oldest
        return (c, PhotosModel(container: c, sortPlace: remembered))
    }

    func testTimelineSortListedMeansNoProbeAndOrderIsOffered() async {
        let house = House()
        newer(house)
        let (_, photos) = sorted(house, features: ["timeline_sort"])
        photos.start()
        defer { photos.stop() }
        await settle("the timeline") { photos.timeline.state.loaded && !photos.items.isEmpty }
        XCTAssertEqual(.supported, photos.sortSupport)
        XCTAssertTrue(photos.offersSort)
        XCTAssertEqual(.oldest, photos.appliedSort)
        XCTAssertTrue(house.lines("GET /api/photos/timeline").allSatisfy { !$0.contains("sort=probe") }, "no probe")
        XCTAssertFalse(timelineLines(house).isEmpty)
        XCTAssertTrue(timelineLines(house).allSatisfy { $0.contains("sort=oldest") })
    }

    func testTimelineSortAbsentFromAListMeansNoProbeNoOrderAndNewestFirst() async {
        let house = House()
        old(house)
        let (_, photos) = sorted(house, features: ["face_thumbs"])
        photos.start()
        defer { photos.stop() }
        await settle("the timeline") { photos.timeline.state.loaded && !photos.items.isEmpty }
        XCTAssertEqual(.absent, photos.sortSupport)
        XCTAssertFalse(photos.offersSort)
        XCTAssertEqual(.newest, photos.appliedSort)
        XCTAssertTrue(house.lines("GET /api/photos/timeline").allSatisfy { !$0.contains("sort=") }, "no probe, no order sent")
    }

    func testNoListAtAnOldHouseProbesAndHidesOrder() async {
        let house = House()
        old(house)
        let (_, photos) = sorted(house, features: nil)
        photos.start()
        defer { photos.stop() }
        await settle("the order is known") { photos.sortSupport == .absent }
        await settle("the timeline") { photos.timeline.state.loaded && !photos.items.isEmpty }
        XCTAssertFalse(photos.offersSort)
        XCTAssertEqual(1, house.lines("GET /api/photos/timeline?limit=1&sort=probe").count)
    }

    func testNoListAtAMainHouseProbesAndOffersOrder() async {
        let house = House()
        newer(house)
        let (_, photos) = sorted(house, features: nil)
        photos.start()
        defer { photos.stop() }
        await settle("the order is known") { photos.sortSupport == .supported }
        await settle("the timeline") { photos.timeline.state.loaded && !photos.items.isEmpty }
        XCTAssertTrue(photos.offersSort)
        XCTAssertEqual(1, house.lines("GET /api/photos/timeline?limit=1&sort=probe").count)
        XCTAssertTrue(timelineLines(house).allSatisfy { $0.contains("sort=oldest") })
    }

    // MARK: - face_suggestions

    func testSuggestionsAreNotAskedForWhereTheListLacksThem() async {
        let house = House()
        old(house)
        let c = container(house)
        c.houseFeatures.set(["face_thumbs"], for: server)
        let same = PhotoSameModel(in: c)
        same.start()
        defer { same.stop() }
        await settle("answered") { same.suggestions.data != nil }
        XCTAssertEqual([], same.pairs)
        XCTAssertTrue(house.lines("GET /api/faces/suggestions").isEmpty, "a call certain to 404 is not made")
    }

    func testSuggestionsAreAskedForWhereListedAndWhereThereIsNoList() async {
        for list in [["face_suggestions"], nil] as [[String]?] {
            StubURLProtocol.reset()
            let house = House()
            house.on("GET /api/faces/suggestions", #"{"suggestions":[]}"#)
            let c = container(house)
            if let list { c.houseFeatures.set(list, for: server) }
            let same = PhotoSameModel(in: c)
            same.start()
            await settle("answered") { same.suggestions.data != nil }
            same.stop()
            XCTAssertEqual(1, house.lines("GET /api/faces/suggestions").count, "\(String(describing: list))")
        }
    }
}
