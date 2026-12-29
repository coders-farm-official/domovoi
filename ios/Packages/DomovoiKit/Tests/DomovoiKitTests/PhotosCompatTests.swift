import XCTest
@testable import DomovoiKit

/// Photos at houses that are released versions (1.5.0 to 1.6.1, tags `v1.5.0`
/// to `v1.6.1`) and at main. What the iPhone uses that main gained after 1.6.1
/// is asked for or shown only where the house has it:
///
///   * a face's own crop (`GET /api/faces/face/{id}/thumb`): an older house
///     has no such page (404), so a face is cut on the phone from its photo's
///     thumbnail as before; main refuses the id the probe asks about (422).
///   * `sort` on the Timeline: an older house ignores a query it does not
///     know (200), main refuses a value it does not take (422).
///   * `GET /api/faces/suggestions`, `small_pictures`, `notice`: absent.
///
/// Each "1.6.1" test has the house answer as 1.6.1 does, and has a main twin.
@MainActor
final class PhotosCompatTests: XCTestCase {

    private let server = "http://192.168.1.20:6369"

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    // MARK: - the house

    private final class House: Sendable {
        let answers = Shared<[String: (status: Int, body: String)]>([:])
        let asked = Shared<[String]>([])

        func on(_ line: String, _ body: String = "{}", status: Int = 200) { answers.mutate { $0[line] = (status, body) } }
        func lines(_ prefix: String) -> [String] { asked.current.filter { $0.hasPrefix(prefix) } }
        func bodies(_ line: String) -> [String] {
            StubURLProtocol.recorded
                .filter { "\($0.httpMethod ?? "GET") \($0.url?.path ?? "")" == line }
                .compactMap { $0.httpBody.flatMap { String(data: $0, encoding: .utf8) } }
        }

        /// How 1.6.1 answers what main gained: no face crop page, no
        /// suggestions, an order it does not know is ignored.
        func is161() {
            on("GET /api/faces/face/0/thumb", #"{"detail":"Not Found"}"#, status: 404)
            on("GET /api/faces/suggestions", #"{"detail":"Not Found"}"#, status: 404)
            on("GET /api/photos/timeline?limit=1&sort=probe", #"{"items":[],"has_more":false,"next_cursor":null}"#)
        }

        /// How main answers the same.
        func isMain() {
            on("GET /api/faces/face/0/thumb", #"{"detail":[{"type":"greater_than_equal","loc":["path","face_id"],"msg":"x"}]}"#, status: 422)
            on("GET /api/photos/timeline?limit=1&sort=probe", #"{"detail":[{"msg":"bad sort"}]}"#, status: 422)
        }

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

    // MARK: - the answers mean what they should

    func testOnlyA404IsNoFaceRouteAndOnlyARefusedValueIsASortTheHouseTakes() {
        XCTAssertEqual(.local, PhotosRules.faceCropSupport(afterStatus: 404))
        XCTAssertEqual(.server, PhotosRules.faceCropSupport(afterStatus: 422))
        XCTAssertEqual(.server, PhotosRules.faceCropSupport(afterStatus: 400))
        for unsure in [nil, 401, 403, 429, 500, 502, 503] {
            XCTAssertEqual(.unknown, PhotosRules.faceCropSupport(afterStatus: unsure), "\(String(describing: unsure)) settles nothing")
        }
        XCTAssertEqual(.supported, PhotosOrganizeRules.sortSupport(afterStatus: 422))
        XCTAssertEqual(.absent, PhotosOrganizeRules.sortSupport(afterStatus: 200))
        XCTAssertEqual(.absent, PhotosOrganizeRules.sortSupport(afterStatus: 404))
        for unsure in [nil, 401, 403, 500, 503] {
            XCTAssertEqual(.unknown, PhotosOrganizeRules.sortSupport(afterStatus: unsure))
        }
        XCTAssertEqual("/api/faces/face/0/thumb", PhotosRules.faceCropProbePath)
        XCTAssertEqual("/api/photos/timeline?limit=1&sort=probe", PhotosOrganizeRules.sortProbePath)
    }

    func testTheOldCropRuleIsBackAndAFacePictureIsNamedByTheHousesWay() {
        let c = PhotosRules.faceCrop([0.4, 0.4, 0.2, 0.2])
        XCTAssertEqual(1 / 0.34, c.scaleX, accuracy: 1e-9)
        XCTAssertEqual(PhotosRules.faceCrop([]), PhotosRules.faceCrop([0, 0, 1, 1]), "no box: the whole picture")
        XCTAssertNil(PhotosRules.faceDrawPath(face, support: .unknown), "nothing is drawn till the house is known")
        XCTAssertEqual("/api/faces/face/42/thumb", PhotosRules.faceDrawPath(face, support: .server))
        XCTAssertEqual("/api/images/thumb?library_id=core%3Apictures&path=a.jpg&size=l",
                       PhotosRules.faceDrawPath(face, support: .local))
        let clip = FaceRow(faceID: 5, libraryID: "core:videos", relPath: "v.mp4", kind: "video")
        XCTAssertEqual("/api/videos/poster?library_id=core%3Avideos&path=v.mp4",
                       PhotosRules.faceDrawPath(clip, support: .local), "a video's face is its poster at any house")
        XCTAssertNil(PhotosRules.faceDrawPath(FaceRow(faceID: 0, kind: "image"), support: .server))
    }

    // MARK: - faces

    func testAt161AFaceIsCutFromItsPhotoAndNeverAskedForFromTheServer() async {
        let house = House()
        house.is161()
        house.on("GET /api/images/thumb", picture)
        let photos = PhotosModel(container: container(house), sortPlace: SavedStateBox())
        let thumbs = photos.thumbs
        XCTAssertEqual(.unknown, thumbs.faceCrops)
        thumbs.wantFace(face)
        XCTAssertTrue(house.lines("GET /api/images").isEmpty, "nothing is asked for before the house is known")
        XCTAssertFalse(thumbs.faceDrawn(face))
        thumbs.settleFaceCrops()
        await settle("the probe") { thumbs.faceCrops == .local }
        thumbs.wantFace(face)
        await settle("the photo's picture") { thumbs.faceDrawn(face) }
        XCTAssertEqual(["GET /api/faces/face/0/thumb"], house.lines("GET /api/faces"),
                       "the one probe, and never a crop of a face")
        XCTAssertEqual(1, house.lines("GET /api/images/thumb").filter { $0.hasSuffix("size=l") }.count)
        // Held like a server crop: dropped with the others, bytes and all.
        thumbs.dropFaces()
        XCTAssertFalse(thumbs.faceDrawn(face))
        XCTAssertEqual(0, thumbs.count)
        XCTAssertEqual(0, thumbs.heldBytes)
    }

    func testAtMainAFaceIsTheServersCropAndThePhotoIsNotAsked() async {
        let house = House()
        house.isMain()
        house.on("GET /api/faces/face/42/thumb", picture)
        let photos = PhotosModel(container: container(house), sortPlace: SavedStateBox())
        let thumbs = photos.thumbs
        thumbs.settleFaceCrops()
        await settle("the probe") { thumbs.faceCrops == .server }
        thumbs.wantFace(face)
        await settle("the crop") { thumbs.faceDrawn(face) }
        XCTAssertTrue(house.lines("GET /api/images").isEmpty)
        thumbs.dropFaces()
        XCTAssertFalse(thumbs.faceDrawn(face))
    }

    func testAnAnswerThatSettlesNothingDrawsNoFaceAndIsAskedAgain() async {
        let house = House()
        house.on("GET /api/faces/face/0/thumb", "{}", status: 403)
        let photos = PhotosModel(container: container(house), sortPlace: SavedStateBox())
        let thumbs = photos.thumbs
        thumbs.settleFaceCrops()
        await settle("asked") { house.lines("GET /api/faces/face/0/thumb").count == 1 }
        await settle("answered") { !thumbs.isProbingFaces }
        XCTAssertEqual(.unknown, thumbs.faceCrops)
        thumbs.wantFace(face)
        XCTAssertFalse(thumbs.faceDrawn(face), "no face is drawn, so none is confirmed")
        XCTAssertTrue(house.lines("GET /api/images").isEmpty && house.lines("GET /api/faces/face/42").isEmpty)
        house.isMain()
        house.on("GET /api/faces/face/42/thumb", picture)
        thumbs.settleFaceCrops()
        await settle("settled") { thumbs.faceCrops == .server }
    }

    func testTheHouseIsAskedAgainWhenTheAppMovesHouse() async {
        let house = House()
        house.is161()
        let photos = PhotosModel(container: container(house), sortPlace: SavedStateBox())
        photos.thumbs.settleFaceCrops()
        await settle("older") { photos.thumbs.faceCrops == .local }
        photos.thumbs.serverChanged()
        XCTAssertEqual(.unknown, photos.thumbs.faceCrops, "the next house may cut faces itself")
    }

    func testAFaceInAVideoIsItsPosterAtAnyHouse() async {
        let house = House()
        house.is161()
        house.on("GET /api/videos/poster", picture)
        let photos = PhotosModel(container: container(house), sortPlace: SavedStateBox())
        let clip = FaceRow(faceID: 5, libraryID: "core:videos", relPath: "v.mp4", kind: "video")
        photos.thumbs.wantFace(clip)
        await settle("the poster") { photos.thumbs.faceDrawn(clip) }
    }

    func testAFaceWhosePictureWillNotDecodeIsNotDrawnAndItsButtonsAreDisabled() async {
        let house = House()
        house.isMain()
        house.on("GET /api/faces/face/42/thumb", picture)
        let photos = PhotosModel(container: container(house), sortPlace: SavedStateBox())
        let thumbs = photos.thumbs
        thumbs.settleFaceCrops()
        await settle("the probe") { thumbs.faceCrops == .server }
        thumbs.wantFace(face)
        await settle("the bytes") { thumbs.faceDrawn(face) }
        XCTAssertTrue(thumbs.mayAct(on: face, busy: false))
        XCTAssertFalse(thumbs.mayAct(on: face, busy: true), "busy still disables")
        // The screen could not decode them.
        thumbs.markUndrawable(face)
        XCTAssertFalse(thumbs.faceDrawn(face))
        XCTAssertFalse(thumbs.mayAct(on: face, busy: false), "confirm, no and split stay disabled")
        XCTAssertFalse(thumbs.mayAct(on: nil, busy: false), "no face, nothing to act on")
        // The mark goes with the crops it was about.
        thumbs.dropFaces()
        thumbs.wantFace(face)
        await settle("again") { thumbs.faceDrawn(face) }
    }

    func testALocalCropThatWillNotDecodeIsNotDrawnEither() async {
        let house = House()
        house.is161()
        house.on("GET /api/images/thumb", picture)
        let photos = PhotosModel(container: container(house), sortPlace: SavedStateBox())
        let thumbs = photos.thumbs
        thumbs.settleFaceCrops()
        await settle("older") { thumbs.faceCrops == .local }
        thumbs.wantFace(face)
        await settle("the photo") { thumbs.faceDrawn(face) }
        thumbs.markUndrawable(path: PhotosRules.faceDrawPath(face, support: .local) ?? "")
        XCTAssertFalse(thumbs.mayAct(on: face, busy: false))
    }

    // MARK: - the Timeline's order

    private static let page = #"{"items":[{"id":7,"library_id":"core:pictures","path":"a.jpg","kind":"image","taken_at":"2024-07-04T12:00:00Z"}],"has_more":false,"next_cursor":null}"#
    private static let understanding = #"{"settings":{"enabled":false},"progress":{"photos":{"total":3}}}"#

    private func timelineLines(_ house: House) -> [String] {
        house.lines("GET /api/photos/timeline").filter { !$0.contains("sort=probe") }
    }

    func testAt161NoOrderIsOfferedAndTheListIsAskedNewestFirstWhateverThePhoneRemembers() async {
        let house = House()
        house.is161()
        house.on("GET /api/media-understanding", Self.understanding)
        house.on("GET /api/photos/timeline", Self.page)
        let remembered = SavedStateBox()
        PhotosSortStore(place: remembered).sort = .oldest
        let photos = PhotosModel(container: container(house), sortPlace: remembered)
        photos.start()
        defer { photos.stop() }
        await settle("the order is known") { photos.sortSupport == .absent }
        await settle("the timeline") { photos.timeline.state.loaded && !photos.items.isEmpty }
        XCTAssertFalse(photos.offersSort, "an Oldest first control would sit over a newest-first list")
        XCTAssertEqual(.newest, photos.appliedSort)
        photos.pick(sort: .oldest)
        XCTAssertEqual(.oldest, photos.sort, "the phone's choice is kept for a house that takes it")
        XCTAssertEqual(.newest, photos.appliedSort)
        XCTAssertFalse(timelineLines(house).isEmpty)
        XCTAssertTrue(timelineLines(house).allSatisfy { !$0.contains("sort=") }, "no order is sent to a house that has one")
    }

    func testAtMainTheOrderIsOfferedAndAnOldestFirstPhoneNeverReadsNewestFirst() async {
        let house = House()
        house.isMain()
        house.on("GET /api/media-understanding", Self.understanding)
        house.on("GET /api/photos/timeline", Self.page)
        let remembered = SavedStateBox()
        PhotosSortStore(place: remembered).sort = .oldest
        let photos = PhotosModel(container: container(house), sortPlace: remembered)
        photos.start()
        defer { photos.stop() }
        await settle("the order is known") { photos.sortSupport == .supported }
        await settle("the timeline") { photos.timeline.state.loaded && !photos.items.isEmpty }
        XCTAssertTrue(photos.offersSort)
        XCTAssertEqual(.oldest, photos.appliedSort)
        XCTAssertFalse(timelineLines(house).isEmpty)
        XCTAssertTrue(timelineLines(house).allSatisfy { $0.contains("sort=oldest") }, "never newest first")
        photos.typed("dog")
        photos.search()
        XCTAssertFalse(photos.offersSort, "a search is best match first")
    }

    func testAnOrderAnswerThatSettlesNothingIsNewestFirstWithNoControlAndIsAskedAgainNextTime() async {
        let house = House()
        house.on("GET /api/photos/timeline?limit=1&sort=probe", "{}", status: 403)
        house.on("GET /api/media-understanding", Self.understanding)
        house.on("GET /api/photos/timeline", Self.page)
        let remembered = SavedStateBox()
        PhotosSortStore(place: remembered).sort = .oldest
        let photos = PhotosModel(container: container(house), sortPlace: remembered)
        photos.start()
        await settle("asked") { house.lines("GET /api/photos/timeline?limit=1&sort=probe").count == 1 }
        await settle("the timeline") { photos.timeline.state.loaded && !photos.items.isEmpty }
        XCTAssertEqual(.unknown, photos.sortSupport)
        XCTAssertFalse(photos.offersSort)
        XCTAssertTrue(timelineLines(house).allSatisfy { !$0.contains("sort=") })
        photos.stop()
        house.isMain()
        photos.start()
        defer { photos.stop() }
        await settle("now known") { photos.sortSupport == .supported }
        await settle("oldest first") { timelineLines(house).contains { $0.contains("sort=oldest") } }
    }

    func testAMoveOfHouseAsksTheNewHouseAboutTheOrder() async {
        let house = House()
        house.is161()
        house.on("GET /api/media-understanding", Self.understanding)
        house.on("GET /api/photos/timeline", Self.page)
        let photos = PhotosModel(container: container(house), sortPlace: SavedStateBox())
        photos.start()
        defer { photos.stop() }
        await settle("older") { photos.sortSupport == .absent }
        house.isMain()
        photos.serverChanged()
        await settle("main") { photos.sortSupport == .supported }
        XCTAssertTrue(photos.offersSort)
    }

    // MARK: - what 1.6.1 does not have is absent, not broken

    func testAt161ThereAreNoSuggestionsNoSmallPicturesAndTheForgetSaysTheUsualWords() async {
        let house = House()
        house.is161()
        house.on("GET /api/media-understanding", #"{"settings":{"enabled":true,"faces":true},"progress":{"photos":{"total":3,"done":3}}}"#)
        house.on("GET /api/faces/people", #"{"people":[{"id":3,"name":"Sam","faces":5,"confirmed":4,"group_id":9}],"groups":[]}"#)
        house.on("POST /api/faces/people/3/forget", #"{"person_id":3,"faces":5}"#)
        let c = container(house)

        let same = PhotoSameModel(in: c)
        same.start()
        await settle("asked") { house.lines("GET /api/faces/suggestions").count == 1 }
        await settle("answered") { same.suggestions.answered }
        XCTAssertTrue(same.pairs.isEmpty, "a 404 is no card")
        XCTAssertNil(same.takeSaid(), "and no toast")
        XCTAssertNil(same.undoOffer)
        same.stop()

        let photos = PhotosModel(container: c, sortPlace: SavedStateBox())
        photos.start()
        defer { photos.stop() }
        await settle("progress") { photos.understanding.data != nil }
        XCTAssertNil(photos.smallPictures)
        XCTAssertFalse(photos.showsSmallPictures)
        XCTAssertFalse(photos.pollsSmallPictures, "no timer for a line that is not there")

        let page = PhotoPersonModel(personID: 3, in: c)
        page.start()
        defer { page.stop() }
        await settle("the person") { page.person != nil }
        page.forget(as: .phone)
        await settle("forgotten") { page.gone }
        let said = page.takeSaidWithKind()
        XCTAssertEqual("face forgotten", said?.text)
        XCTAssertEqual(false, said?.isNotice)
        XCTAssertFalse(house.bodies("POST /api/faces/people/3/forget").contains { $0.contains("confirm_merged") }, "no confirm_merged to a house with no warning")
    }
}
