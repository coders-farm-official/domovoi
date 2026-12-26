import XCTest
@testable import DomovoiKit

/// Photos parity (server batch 5, web PR #211): the order, "Same person?"
/// with Undo, the server's face crop, "Preparing small pictures" with
/// Pause, and the server's `notice` said instead of a success line.
@MainActor
final class PhotosParityTests: XCTestCase {

    private let server = "http://192.168.1.20:6369"

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        HeldGate.openEverything()
        StubURLProtocol.reset()
        super.tearDown()
    }

    // MARK: - 5. the server's notice

    func testANoticeIsReadFromAnAnswerAndAnEmptyAnswerHasNone() {
        XCTAssertEqual("Sam’s faces were removed too.", ServerNotice.read(Data(#"{"person_id":3,"notice":"Sam’s faces were removed too."}"#.utf8)))
        XCTAssertNil(ServerNotice.read(Data()), "a 204 has no body")
        XCTAssertNil(ServerNotice.read(Data(#"{"faces":4}"#.utf8)))
        XCTAssertNil(ServerNotice.read(Data(#"{"notice":7}"#.utf8)), "only a string is a notice")
        XCTAssertNil(ServerNotice.read(Data(#"{"notice":"  \n\t "}"#.utf8)), "nothing left once tidied")
        XCTAssertNil(ServerNotice.read(Data(#"["notice"]"#.utf8)))
        XCTAssertNil(ServerNotice.read(Data("not json".utf8)))
    }

    func testANoticeIsPlainTextOneLineAndCapped() {
        XCTAssertEqual("one two three", ServerNotice.tidy("  one\n\ntwo \t three  "))
        XCTAssertEqual("ab", ServerNotice.tidy("a\u{0007}b"), "control characters are dropped")
        XCTAssertEqual("a b", ServerNotice.tidy("a\u{200B} b"), "zero-width format characters are dropped")
        XCTAssertEqual("<b>hi</b> [x](http://e)", ServerNotice.tidy("<b>hi</b> [x](http://e)"), "markup stays as typed: it is drawn verbatim")
        XCTAssertEqual(4000, ServerNotice.maxLength, "Android's cap, for notices and the merge warning")
        XCTAssertGreaterThanOrEqual(ServerNotice.maxScalars, ServerNotice.maxLength, "the scalar cut never comes before the length cut")
        let long = String(repeating: "x", count: 4001)
        let capped = ServerNotice.tidy(long)
        XCTAssertEqual(ServerNotice.maxLength, capped?.count)
        XCTAssertEqual(String(repeating: "x", count: 3999) + "…", capped, "one over: cut to 4,000 with the ellipsis")
        XCTAssertEqual(String(repeating: "x", count: 4000), ServerNotice.tidy(String(repeating: "x", count: 4000)), "at the cap: untouched")
    }

    func testALongForgetNoticeComesThroughWhole() {
        // 1,448 characters: one other person with 100-character names.
        let words = (0..<241).map { _ in "abcde" }.joined(separator: " ") // 241*5 + 240 = 1,445, + 3
        let notice = words + " en"
        XCTAssertEqual(1448, notice.count)
        XCTAssertEqual(notice, ServerNotice.tidy(notice))
        let body = try? JSONSerialization.data(withJSONObject: ["notice": notice])
        XCTAssertEqual(notice, body.flatMap(ServerNotice.read), "read keeps it whole too")
        XCTAssertEqual(ForgetSaid(text: notice, isNotice: true), body.map { ForgetSaid.from($0, usual: "face forgotten") })
    }

    func testALongNoticeInANonLatinScriptFitsTheBodyLimit() {
        // 4,000 characters of 3-byte text, and again with every one escaped
        // as \uXXXX (6 bytes each): both are under the body limit and read whole.
        let cjk = String(repeating: "忘", count: 4000)
        let plain = Data((#"{"notice":""# + cjk + #""}"#).utf8)
        XCTAssertLessThanOrEqual(plain.count, ServerNotice.maxBody)
        XCTAssertEqual(cjk, ServerNotice.read(plain))
        let escaped = Data((#"{"notice":""# + String(repeating: #"\u5FD8"#, count: 4000) + #""}"#).utf8)
        XCTAssertLessThanOrEqual(escaped.count, ServerNotice.maxBody)
        XCTAssertEqual(cjk, ServerNotice.read(escaped))
        // Emoji escaped as surrogate pairs (12 bytes each) at the cap too.
        let pairs = Data((#"{"notice":""# + String(repeating: #"\uD83D\uDC31"#, count: 4000) + #""}"#).utf8)
        XCTAssertLessThanOrEqual(pairs.count, ServerNotice.maxBody)
        XCTAssertEqual(String(repeating: "🐱", count: 4000), ServerNotice.read(pairs))
        // Over the cap in a long script: cut at 4,000, with the ellipsis.
        let over = Data((#"{"notice":""# + String(repeating: "忘", count: 4001) + #""}"#).utf8)
        XCTAssertEqual(String(repeating: "忘", count: 3999) + "…", ServerNotice.read(over))
    }

    func testANoticeIsBoundedInScalarsAndBytes() {
        // A short-looking line of combining marks is cut by scalars too.
        let zalgo = "a" + String(repeating: "\u{0301}", count: 20_000)
        let tidy = ServerNotice.tidy(zalgo)
        XCTAssertLessThanOrEqual(tidy?.unicodeScalars.count ?? .max, ServerNotice.maxScalars)
        // A body over 64 KB is not read for a notice at all.
        let big = #"{"notice":""# + String(repeating: "x", count: 70_000) + #""}"#
        XCTAssertGreaterThan(big.utf8.count, ServerNotice.maxBody)
        XCTAssertNil(ServerNotice.read(Data(big.utf8)))
        let ok = #"{"notice":""# + String(repeating: "x", count: 60_000) + #""}"#
        XCTAssertEqual(ServerNotice.maxLength, ServerNotice.read(Data(ok.utf8))?.count, "under 64 KB: read, then capped")
    }

    func testARefusalSentenceIsTidiedLikeANotice() {
        XCTAssertEqual("ab c", PhotosRules.refusalDetail(#"{"detail":"a\u0007b   c"}"#))
        XCTAssertNil(PhotosRules.refusalDetail(#"{"detail":"  \n "}"#))
        XCTAssertEqual("not undone: ab c", SamePersonRules.notUndone("a\u{7}b\n c"))
        XCTAssertEqual(ServerNotice.maxLength, PhotosRules.refusalDetail(#"{"detail":""# + String(repeating: "y", count: 5000) + #""}"#)?.count)
    }

    func testANoticeIsSaidInsteadOfTheUsualLine() {
        let with = ForgetSaid.from(Data(#"{"notice":"Alex’s faces went too."}"#.utf8), usual: "face forgotten")
        XCTAssertEqual(ForgetSaid(text: "Alex’s faces went too.", isNotice: true), with)
        XCTAssertEqual(ForgetSaid(text: "face forgotten", isNotice: false), ForgetSaid.from(Data(), usual: "face forgotten"))
        XCTAssertEqual(ForgetSaid(text: "face forgotten", isNotice: false), ForgetSaid.from(Data("{}".utf8), usual: "face forgotten"))
    }

    /// A little stub house, by method and path.
    private final class House: Sendable {
        let answers = Shared<[String: (status: Int, body: String)]>([:])
        let asked = Shared<[(line: String, body: String)]>([])

        func on(_ line: String, _ body: String, status: Int = 200) { answers.mutate { $0[line] = (status, body) } }
        func lines(_ prefix: String) -> [String] { asked.current.map(\.line).filter { $0.hasPrefix(prefix) } }
        /// The bodies sent to exactly this method and path.
        func bodies(_ line: String) -> [String] {
            StubURLProtocol.recorded
                .filter { "\($0.httpMethod ?? "GET") \($0.url?.path ?? "")" == line }
                .compactMap { $0.httpBody.flatMap { String(data: $0, encoding: .utf8) } }
        }

        /// This house's mark, sent by its own container's session. The stub's
        /// dispatcher is global, so a model from an earlier house in the same
        /// case (still running until its `defer`) reaches whichever house was
        /// installed last: its requests landed in the new house's `asked`,
        /// and a newest-first line from the first model failed an assertion
        /// about the second. A request without this house's mark is answered
        /// and not recorded.
        let tag = UUID().uuidString
        static let tagHeader = "X-Test-House"

        func install() {
            StubURLProtocol.dispatch { [self] request in
                guard request.value(forHTTPHeaderField: Self.tagHeader) == tag else {
                    return .json("{}", status: 404)
                }
                guard let url = request.url, let parts = URLComponents(url: url, resolvingAgainstBaseURL: false)
                else { return .json("{}", status: 404) }
                if parts.path == "/api/health" {
                    let challenge = (parts.queryItems ?? []).first { $0.name == "challenge" }?.value
                    return .json((try? TestIdentity.real.healthBody(challenge: challenge)) ?? "{}")
                }
                let method = request.httpMethod ?? "GET"
                let line = parts.query.map { "\(method) \(parts.path)?\($0)" } ?? "\(method) \(parts.path)"
                asked.mutate { $0.append((line, "")) }
                let all = answers.current
                if let a = all[line] ?? all["\(method) \(parts.path)"] { return .json(a.body, status: a.status) }
                return .json("{}")
            }
        }
    }

    private var store: InMemoryShellStore?
    private var lastContainer: AppContainer?

    private func container(_ house: House) -> AppContainer {
        house.install()
        let store = InMemoryShellStore(serverURL: server, token: "household-abc")
        store.trustServer(server, identity: TestIdentity.real.pin)
        self.store = store
        let made = AppContainer(
            store: store,
            vault: TokenVault(items: InMemoryKeychain()),
            lock: HouseholdLock(),
            clock: { 0 },
            configuration: StubURLProtocol.session(timeout: 2) { configuration in
                var headers = configuration.httpAdditionalHeaders ?? [:]
                headers[House.tagHeader] = house.tag
                configuration.httpAdditionalHeaders = headers
            }
        )
        lastContainer = made
        return made
    }

    private func settle(_ what: String, file: StaticString = #filePath, line: UInt = #line,
                        _ done: @MainActor () -> Bool) async {
        await settleOnWall(done, what, file: file, line: line)
    }

    private static let overview = #"{"people":[{"id":3,"name":"Sam","faces":5,"confirmed":4,"group_id":9,"merged_warning":"Alex’s faces were put together with Sam’s today and go too."}],"groups":[]}"#

    func testForgetSaysTheServersNoticeInsteadOfFaceForgotten() async {
        let house = House()
        house.on("GET /api/faces/people", Self.overview)
        house.on("POST /api/faces/people/3/forget", #"{"person_id":3,"faces":5,"notice":"Alex’s faces, put together with Sam’s, were removed too."}"#)
        let page = PhotoPersonModel(personID: 3, in: container(house))
        page.start()
        defer { page.stop() }
        await settle("the overview") { page.person?.mergedWarning != nil }
        page.forget(as: .phone, shownWarning: page.person?.mergedWarning)
        await settle("the forget") { page.gone }
        let said = page.takeSaidWithKind()
        XCTAssertEqual("Alex’s faces, put together with Sam’s, were removed too.", said?.text)
        XCTAssertEqual(true, said?.isNotice)
        // The warning was shown in the confirmation, so it is confirmed.
        XCTAssertTrue(house.bodies("POST /api/faces/people/3/forget").contains { $0.contains("confirm_merged") })
    }

    func testForgetWithNoNoticeSaysTheDashboardsWordsAndNothingIsClaimedOnARefusal() async {
        let house = House()
        house.on("GET /api/faces/people", #"{"people":[{"id":3,"name":"Sam","faces":5,"confirmed":4,"group_id":9}],"groups":[]}"#)
        house.on("POST /api/faces/people/3/forget", #"{"person_id":3,"faces":5}"#)
        let page = PhotoPersonModel(personID: 3, in: container(house))
        page.start()
        defer { page.stop() }
        await settle("the overview") { page.person != nil }
        page.forget(as: .phone)
        await settle("the forget") { page.gone }
        let said = page.takeSaidWithKind()
        XCTAssertEqual("face forgotten", said?.text)
        XCTAssertEqual(false, said?.isNotice)
        XCTAssertFalse(house.bodies("POST /api/faces/people/3/forget").contains { $0.contains("confirm_merged") }, "no warning: nothing to confirm")

        // A refusal: the server's sentence, never "face forgotten", and the page stays.
        let no = House()
        no.on("GET /api/faces/people", #"{"people":[{"id":3,"name":"Sam","faces":5,"confirmed":4,"group_id":9}],"groups":[]}"#)
        no.on("POST /api/faces/people/3/forget", #"{"detail":"only an admin can forget Sam’s face"}"#, status: 403)
        let refused = PhotoPersonModel(personID: 3, in: container(no))
        refused.start()
        defer { refused.stop() }
        await settle("the overview") { refused.person != nil }
        refused.forget(as: .phone)
        await settle("the refusal") { refused.said != nil }
        XCTAssertEqual("not done: only an admin can forget Sam’s face", refused.takeSaidWithKind()?.text)
        XCTAssertFalse(refused.gone)
    }

    func testForgetConfirmsOnlyTheWarningThePersonWasShown() async {
        let house = House()
        house.on("GET /api/faces/people", Self.overview)
        house.on("POST /api/faces/people/3/forget", #"{"detail":"Alex’s faces were put together with Sam’s today"}"#, status: 409)
        let page = PhotoPersonModel(personID: 3, in: container(house))
        page.start()
        defer { page.stop() }
        await settle("the overview") { page.person?.mergedWarning != nil }
        // Shown nothing, or some other text: no flag; the server's 409 speaks.
        page.forget(as: .phone, shownWarning: nil)
        await settle("the 409") { page.said != nil }
        _ = page.takeSaidWithKind()
        await settle("idle") { !page.busy }
        page.forget(as: .phone, shownWarning: "an older warning")
        await settle("the second 409") { page.said != nil }
        XCTAssertFalse(house.bodies("POST /api/faces/people/3/forget").contains { $0.contains("confirm_merged") }, "never confirms what it wasn't shown")
        XCTAssertFalse(page.gone)
        _ = page.takeSaidWithKind()
        await settle("idle again") { !page.busy }
        // Shown the very text now held: confirmed.
        page.forget(as: .phone, shownWarning: page.person?.mergedWarning)
        await settle("the third") { house.bodies("POST /api/faces/people/3/forget").contains { $0.contains("confirm_merged") } }
    }

    func testTheForgetConfirmationCarriesTheMergedWarningFirst() {
        XCTAssertEqual(PhotosRules.forgetBody("Sam"), PhotosRules.forgetBody("Sam", warning: nil))
        XCTAssertTrue(PhotosRules.forgetBody("Sam", warning: "Alex’s faces go too.").hasPrefix("Alex’s faces go too.\n\nThis deletes every saved face of Sam"))
    }

    // MARK: - 1. order

    func testTheOrdersAreTheDashboardsAndTheKeyIsThePhotosKey() {
        XCTAssertEqual(["Newest first", "Oldest first"], PhotosSort.allCases.map(\.label))
        XCTAssertEqual("Order", PhotosSort.heading)
        XCTAssertEqual("Order photos by", PhotosSort.spokenLabel)
        XCTAssertEqual("domovoi.sort.photos", PhotosSort.storageKey)
    }

    func testTheOrderIsRememberedAndAnUnknownValueIsNewest() {
        let box = SavedStateBox()
        let store = PhotosSortStore(place: box)
        XCTAssertEqual(.newest, store.sort, "nothing saved: newest")
        store.sort = .oldest
        XCTAssertEqual(.oldest, PhotosSortStore(place: box).sort, "a second store over the same place reads it back")
        store.sort = .newest
        XCTAssertEqual(.newest, PhotosSortStore(place: box).sort)
        box.write(Data("sideways".utf8))
        XCTAssertEqual(.newest, PhotosSortStore(place: box).sort)
    }

    func testOnlyTheOldestOrderIsSentAsTheDashboardDoes() {
        XCTAssertEqual("/api/photos/timeline", PhotosOrganizeRules.timelinePath(month: nil))
        XCTAssertEqual("/api/photos/timeline", PhotosOrganizeRules.timelinePath(month: nil, sort: .newest))
        XCTAssertEqual("/api/photos/timeline?sort=oldest", PhotosOrganizeRules.timelinePath(month: nil, sort: .oldest))
        XCTAssertEqual("/api/photos/timeline?month=2024-06&sort=oldest",
                       PhotosOrganizeRules.timelinePath(month: PhotoMonth(year: 2024, month: 6), sort: .oldest))
    }

    func testPickingAnOrderAsksTheTimelineAgainAndThePhoneRemembersIt() async {
        let house = House()
        house.on("GET /api/media-understanding", #"{"settings":{"enabled":false},"progress":{"photos":{"total":3}}}"#)
        house.on("GET /api/photos/timeline", #"{"items":[{"id":7,"library_id":"core:pictures","path":"a.jpg","kind":"image","taken_at":"2024-07-04T12:00:00Z"}],"has_more":false,"next_cursor":null}"#)
        // A house that takes an order refuses the probe's made-up one.
        house.on("GET /api/photos/timeline?limit=1&sort=probe", "{}", status: 422)
        let box = SavedStateBox()
        let photos = PhotosModel(container: container(house), sortPlace: box)
        XCTAssertEqual(.newest, photos.sort)
        photos.start()
        defer { photos.stop() }
        await settle("the timeline") { photos.timeline.state.loaded }
        await settle("the order is known") { photos.sortSupport == .supported }
        XCTAssertTrue(house.lines("GET /api/photos/timeline").filter { !$0.contains("sort=probe") }.allSatisfy { !$0.contains("sort=") },
                      "newest is the server's default")
        photos.pick(sort: .oldest)
        await settle("oldest") { house.lines("GET /api/photos/timeline?").contains { $0.contains("sort=oldest") } }
        XCTAssertEqual(.oldest, photos.sort)
        XCTAssertEqual(.oldest, PhotosSortStore(place: box).sort)

        // Next time the phone opens Photos, oldest first from the first page.
        let again = House()
        again.on("GET /api/media-understanding", #"{"settings":{"enabled":false},"progress":{"photos":{"total":3}}}"#)
        again.on("GET /api/photos/timeline", #"{"items":[],"has_more":false,"next_cursor":null}"#)
        again.on("GET /api/photos/timeline?limit=1&sort=probe", "{}", status: 422)
        let next = PhotosModel(container: container(again), sortPlace: box)
        XCTAssertEqual(.oldest, next.sort)
        next.start()
        defer { next.stop() }
        await settle("the first page") { again.lines("GET /api/photos/timeline").contains { $0.contains("sort=oldest") } }
        XCTAssertFalse(again.lines("GET /api/photos/timeline").contains { !$0.contains("sort=oldest") && !$0.contains("sort=probe") },
                       "never newest first: \(again.lines("GET /api/photos/timeline")) support=\(next.sortSupport)")

        // A search is best match first: no order is sent, and the control is not offered.
        next.typed("dog")
        next.search()
        await settle("the search") { !again.lines("GET /api/media/search?q=dog").isEmpty }
        XCTAssertFalse(next.offersSort)
        XCTAssertTrue(again.lines("GET /api/media/search").allSatisfy { !$0.contains("sort=") })
        next.clearSearch()
        XCTAssertTrue(next.offersSort)
    }

    // MARK: - 4. "Preparing small pictures"

    func testSmallPicturesAreReadLeniently() throws {
        let mu = try JSONDecoder().decode(MediaUnderstanding.self, from: Data(#"""
        {"settings":{"enabled":true},"progress":{},"small_pictures":{"paused":false,"done":1200,"total":2000,"waiting":"music"}}
        """#.utf8))
        XCTAssertEqual(SmallPictures(paused: false, done: 1200, total: 2000, waiting: "music"), mu.smallPictures)
        let none = try JSONDecoder().decode(MediaUnderstanding.self, from: Data(#"{"settings":{},"small_pictures":null}"#.utf8))
        XCTAssertNil(none.smallPictures, "null: nothing to say")
        let older = try JSONDecoder().decode(MediaUnderstanding.self, from: Data(#"{"settings":{}}"#.utf8))
        XCTAssertNil(older.smallPictures, "an older server")
        let odd = try JSONDecoder().decode(MediaUnderstanding.self, from: Data(#"{"settings":{},"small_pictures":{"done":"many","total":5}}"#.utf8))
        XCTAssertEqual(SmallPictures(paused: false, done: 0, total: 5, waiting: nil), odd.smallPictures)
    }

    func testTheSmallPicturesLineAndButtonAreTheDashboards() {
        let going = SmallPictures(done: 1200, total: 2000)
        XCTAssertEqual("Preparing small pictures: 1,200 of 2,000", SmallPicturesRules.line(going))
        XCTAssertEqual("So Photos opens quickly. It waits while the house is busy.", SmallPicturesRules.reason(going))
        XCTAssertEqual("Pause pictures", SmallPicturesRules.buttonLabel(going))
        XCTAssertEqual("paused", SmallPicturesRules.done(from: going))
        XCTAssertEqual("Waiting while music is playing.", SmallPicturesRules.reason(SmallPictures(done: 1, total: 2, waiting: "music")))
        XCTAssertEqual("Waiting while a video is being watched.", SmallPicturesRules.reason(SmallPictures(done: 1, total: 2, waiting: "video")))
        XCTAssertEqual("Waiting while the house is busy with other work.", SmallPicturesRules.reason(SmallPictures(done: 1, total: 2, waiting: "busy")))
        XCTAssertEqual(SmallPicturesRules.whyDefault, SmallPicturesRules.reason(SmallPictures(done: 1, total: 2, waiting: "weather")), "a reason it doesn't know says the usual")
        let paused = SmallPictures(paused: true, done: 1200, total: 2000, waiting: "music")
        XCTAssertEqual("Preparing small pictures is paused.", SmallPicturesRules.line(paused))
        XCTAssertEqual(SmallPicturesRules.whyDefault, SmallPicturesRules.reason(paused), "paused: no reason to wait")
        XCTAssertEqual("Resume pictures", SmallPicturesRules.buttonLabel(paused))
        XCTAssertEqual("carrying on", SmallPicturesRules.done(from: paused))
        XCTAssertEqual(#"{"paused":true}"#, String(data: SmallPicturesRules.body(pause: true), encoding: .utf8))
        XCTAssertEqual("/api/media-understanding/small-pictures", SmallPicturesRules.path)
    }

    func testTheLineShowsWhileSomeAreLeftOrPausedAndPollsOnlyWhileGoing() {
        XCTAssertFalse(SmallPicturesRules.shown(nil))
        XCTAssertFalse(SmallPicturesRules.shown(SmallPictures(done: 5, total: 5)), "all done")
        XCTAssertTrue(SmallPicturesRules.shown(SmallPictures(done: 4, total: 5)))
        XCTAssertTrue(SmallPicturesRules.shown(SmallPictures(paused: true, done: 5, total: 5)), "paused stays: it is where Resume is")
        XCTAssertTrue(SmallPicturesRules.shouldPoll(SmallPictures(done: 4, total: 5)))
        XCTAssertFalse(SmallPicturesRules.shouldPoll(SmallPictures(paused: true, done: 4, total: 5)))
        XCTAssertFalse(SmallPicturesRules.shouldPoll(SmallPictures(done: 5, total: 5)))
        XCTAssertFalse(SmallPicturesRules.shouldPoll(nil))
        XCTAssertEqual(15, SmallPicturesRules.pollSeconds)
    }

    func testPausingWithoutAdminSendsNothingAndSaysSo() async {
        let house = House()
        house.on("GET /api/media-understanding", #"{"settings":{"enabled":true},"progress":{"photos":{"total":9,"done":1,"left":8}},"small_pictures":{"paused":false,"done":1,"total":9}}"#)
        let photos = PhotosModel(container: container(house), sortPlace: SavedStateBox())
        photos.start()
        defer { photos.stop() }
        await settle("the progress") { photos.showsSmallPictures }
        XCTAssertTrue(photos.pollsSmallPictures)
        photos.toggleSmallPictures()
        await settle("the answer") { photos.said != nil }
        XCTAssertEqual(adminOnly, photos.takeSaid().map(PhotoFacesCaller.unprefixed), "the server would refuse: the phone says so, claims nothing")
        XCTAssertTrue(house.lines("POST /api/media-understanding/small-pictures").isEmpty)
    }

    // MARK: - 3. the server's face crop

    func testAFaceIsTheServersCropNotAClientSideOne() {
        XCTAssertEqual("/api/faces/face/42/thumb", PhotosRules.faceThumbPath(42))
        XCTAssertEqual("face\n\n42\n", PhotosRules.faceThumbIdent(42))
        XCTAssertTrue(PhotosRules.hasServerCrop(FaceRow(faceID: 42, kind: "image")))
        XCTAssertTrue(PhotosRules.hasServerCrop(FaceRow(faceID: 42)))
        XCTAssertFalse(PhotosRules.hasServerCrop(FaceRow(faceID: 42, kind: "video")), "a video's face shows its poster")
        XCTAssertFalse(PhotosRules.hasServerCrop(FaceRow(faceID: 0)))
    }

    func testTheWorkersPushNamesAFaceByItsId() {
        let push: [String: Any] = ["items": [
            ["kind": "face", "path": "42"],
            ["kind": "thumb", "library_id": "core:pictures", "path": "a.jpg", "size": "m"],
            ["kind": "face", "path": ""],
        ]]
        XCTAssertEqual([PhotosRules.faceThumbIdent(42), PhotosRules.thumbIdent(libraryID: "core:pictures", path: "a.jpg", video: false)],
                       PhotosRules.readyIdents(push))
    }

    func testAFaceCropWaitsForThePushAndIsDroppedOnAForget() async {
        let ident = PhotosRules.faceThumbIdent(42)
        let path = PhotosRules.faceThumbPath(42)
        let calls = Shared<Int>(0)
        let store = PhotoThumbStore(fetch: { _ in
            let n = calls.mutate { $0 += 1; return $0 }
            return n == 1 ? Data() : Data(repeating: 7, count: 200)
        })
        store.want(path, ident: ident)
        await settle("the 204") { store.thumb(path) == .waiting }
        store.ready([ident])
        await settle("the crop") { if case .image? = store.thumb(path) { true } else { false } }
        XCTAssertEqual(2, calls.current)
        let photo = "/api/images/thumb?library_id=core%3Apictures&path=a.jpg&size=m"
        store.want(photo, ident: "x")
        await settle("the photo") { if case .image? = store.thumb(photo) { true } else { false } }
        store.dropFaces()
        XCTAssertNil(store.thumb(path), "a forgotten face is not kept")
        XCTAssertEqual(1, store.count, "photos stay")
        XCTAssertEqual(200, store.heldBytes, "only the photo's bytes are left")
    }

    // MARK: - 2. "Same person?"

    private static let suggestions = #"""
    {"suggestions":[
      {"into":{"group_id":1,"person_id":null,"name":null,"faces":6,"cover":{"face_id":11,"library_id":"core:pictures","rel_path":"a.jpg","kind":"image","box":[0.1,0.1,0.2,0.2]}},
       "other":{"group_id":2,"person_id":null,"name":null,"faces":3,"cover":{"face_id":22,"library_id":"core:pictures","rel_path":"b.jpg","kind":"image","box":[0.1,0.1,0.2,0.2]}}},
      {"into":{"group_id":5,"person_id":3,"name":"Sam","faces":9,"cover":null},"other":{"group_id":5,"faces":1}},
      {"into":"wrong"}
    ]}
    """#

    func testSuggestionsAreReadLeniently() throws {
        let doc = try JSONDecoder().decode(FaceSuggestionsAnswer.self, from: Data(Self.suggestions.utf8))
        XCTAssertEqual(["1:2"], doc.suggestions.map(\.id), "a pair of the same group and a bad row are left off")
        XCTAssertEqual(11, doc.suggestions[0].into.cover?.faceID)
        XCTAssertEqual(#"{"faces":[11,22]}"#, doc.suggestions[0..<1].compactMap(SamePersonRules.notSameBody).first.flatMap { String(data: $0, encoding: .utf8) })
        let twice = try JSONDecoder().decode(FaceSuggestionsAnswer.self, from: Data(#"""
        {"suggestions":[
          {"into":{"group_id":1},"other":{"group_id":2,"faces":1}},
          {"into":{"group_id":1},"other":{"group_id":2,"faces":9}}]}
        """#.utf8))
        XCTAssertEqual(1, twice.suggestions.count, "one row per pair")
        XCTAssertEqual(1, twice.suggestions.first?.other.faces, "the first stays")
        let bare = FaceSuggestion(into: FaceSuggestionSide(groupID: 1, cover: nil), other: FaceSuggestionSide(groupID: 2))
        XCTAssertNil(SamePersonRules.notSameBody(bare), "No needs a face on each side")
    }

    func testTheSamePersonWordsAndBodiesAreTheDashboards() {
        XCTAssertEqual("same person?", SamePersonRules.title)
        XCTAssertEqual("these look alike, but Domovoi isn’t sure", SamePersonRules.sub)
        XCTAssertEqual("Yes, same person", SamePersonRules.yes)
        XCTAssertEqual("No", SamePersonRules.no)
        XCTAssertEqual("Is this Sam?", SamePersonRules.isThis("Sam"))
        XCTAssertEqual("put together", SamePersonRules.putTogether)
        XCTAssertEqual("undone", SamePersonRules.undone)
        XCTAssertEqual("Undo", SamePersonRules.undoLabel)
        XCTAssertEqual("not undone: that merge is too old", SamePersonRules.notUndone("that merge is too old"))
        XCTAssertEqual(#"{"groups":[2],"into":1}"#, String(data: SamePersonRules.mergeBody(into: 1, other: 2), encoding: .utf8))
        XCTAssertEqual(#"{"undo":"abc"}"#, String(data: SamePersonRules.undoBody("abc"), encoding: .utf8))
        XCTAssertEqual("abc", SamePersonRules.undoID(in: Data(#"{"group_id":1,"merged":1,"undo":"abc"}"#.utf8)))
        XCTAssertNil(SamePersonRules.undoID(in: Data(#"{"merged":1}"#.utf8)))
        XCTAssertNil(SamePersonRules.undoID(in: Data(#"{"undo":""}"#.utf8)))
        XCTAssertNil(SamePersonRules.undoID(in: Data(#"{"undo":7}"#.utf8)))
        XCTAssertNil(SamePersonRules.undoID(in: Data(String(repeating: "x", count: 5).utf8)))
    }

    func testTheUndoIsOfferedForADayLessAnHour() {
        let t = Date(timeIntervalSince1970: 1_000_000)
        let undo = MergeUndo(id: "u", offeredAt: t)
        XCTAssertTrue(undo.isOpen(now: t))
        XCTAssertTrue(undo.isOpen(now: t.addingTimeInterval(23 * 3600 - 1)))
        XCTAssertFalse(undo.isOpen(now: t.addingTimeInterval(23 * 3600)))
    }

    func testYesMergesAndOffersUndoWhichPutsItBack() async {
        let house = House()
        house.on("GET /api/faces/suggestions", Self.suggestions)
        house.on("POST /api/faces/merge", #"{"group_id":1,"person_id":null,"merged":1,"undo":"u-1"}"#)
        house.on("POST /api/faces/merge/undo", #"{"restored":1}"#)
        let clock = Shared<Date>(Date(timeIntervalSince1970: 5_000_000))
        let same = PhotoSameModel(in: container(house), now: { clock.current })
        let changed = Shared<Int>(0)
        same.onChanged = { changed.mutate { $0 += 1 } }
        same.start()
        defer { same.stop() }
        await settle("the pairs") { same.pairs.count == 1 }
        XCTAssertNil(same.undoOffer, "nothing merged yet: no Undo")

        same.yes(same.pairs[0])
        await settle("the merge") { same.undoOffer != nil }
        XCTAssertEqual("put together", same.takeSaid())
        XCTAssertEqual("u-1", same.undoOffer?.id)
        XCTAssertEqual([#"{"groups":[2],"into":1}"#], house.bodies("POST /api/faces/merge"))
        XCTAssertGreaterThanOrEqual(changed.current, 1, "the People list reads again")

        // Past its window the offer is gone.
        clock.mutate { $0 = $0.addingTimeInterval(24 * 3600) }
        XCTAssertNil(same.undoOffer)
        clock.mutate { $0 = $0.addingTimeInterval(-24 * 3600) }

        same.undoMerge()
        await settle("the undo") { same.said != nil }
        XCTAssertEqual("undone", same.takeSaid())
        XCTAssertNil(same.undoOffer, "pressed: gone")
        XCTAssertEqual([#"{"undo":"u-1"}"#], house.bodies("POST /api/faces/merge/undo"))
    }

    func testAFailedMergeClaimsNothingAndOffersNoUndo() async {
        let house = House()
        house.on("GET /api/faces/suggestions", Self.suggestions)
        house.on("POST /api/faces/merge", #"{"detail":"only an admin can merge a named person's faces"}"#, status: 403)
        let same = PhotoSameModel(in: container(house))
        same.start()
        defer { same.stop() }
        await settle("the pairs") { same.pairs.count == 1 }
        same.yes(same.pairs[0])
        await settle("the refusal") { same.said != nil }
        XCTAssertEqual("not done: only an admin can merge a named person's faces", same.takeSaid())
        XCTAssertNil(same.undoOffer)
    }

    func testAMergeWithNoUndoSaysPutTogetherAndOffersNone() async {
        let house = House()
        house.on("GET /api/faces/suggestions", Self.suggestions)
        house.on("POST /api/faces/merge", #"{"group_id":1,"merged":1}"#)
        let same = PhotoSameModel(in: container(house))
        same.start()
        defer { same.stop() }
        await settle("the pairs") { same.pairs.count == 1 }
        same.yes(same.pairs[0])
        await settle("the merge") { same.said != nil }
        XCTAssertEqual("put together", same.takeSaid())
        XCTAssertNil(same.undoOffer)
    }

    func testAFailedUndoSaysNotUndoneInTheServersWords() async {
        let house = House()
        house.on("GET /api/faces/suggestions", Self.suggestions)
        house.on("POST /api/faces/merge", #"{"undo":"u-9"}"#)
        house.on("POST /api/faces/merge/undo", #"{"detail":"that merge can’t be undone any more"}"#, status: 409)
        let same = PhotoSameModel(in: container(house))
        same.start()
        defer { same.stop() }
        await settle("the pairs") { same.pairs.count == 1 }
        same.yes(same.pairs[0])
        await settle("the merge") { same.undoOffer != nil }
        _ = same.takeSaid()
        same.undoMerge()
        await settle("the answer") { same.said != nil }
        XCTAssertEqual("not undone: that merge can’t be undone any more", same.takeSaid())
    }

    func testNoSendsTheTwoCoversAndDismissingClearsTheUndo() async {
        let house = House()
        house.on("GET /api/faces/suggestions", Self.suggestions)
        house.on("POST /api/faces/not-same", #"{"ok":true}"#)
        house.on("POST /api/faces/merge", #"{"undo":"u-2"}"#)
        let same = PhotoSameModel(in: container(house))
        same.start()
        defer { same.stop() }
        await settle("the pairs") { same.pairs.count == 1 }
        same.no(same.pairs[0])
        await settle("the answer") { !house.bodies("POST /api/faces/not-same").isEmpty }
        XCTAssertEqual([#"{"faces":[11,22]}"#], house.bodies("POST /api/faces/not-same"))
        XCTAssertNil(same.takeSaid(), "the dashboard says nothing after No")
        await settle("idle") { !same.busy }
        same.yes(same.pairs[0])
        await settle("the merge") { same.undoOffer != nil }
        same.dismissUndo()
        XCTAssertNil(same.undoOffer)
    }

    // MARK: - face crops are dropped (M1, L2) and a failed picture is not hammered (I3)

    func testADropDuringAFetchLeavesNothingAndTheHookRuns() async {
        let path = PhotosRules.faceThumbPath(42)
        let release = HeldGate()
        let started = Shared<Int>(0)
        let finished = Shared<Int>(0)
        let store = PhotoThumbStore(fetch: { _ in
            started.mutate { $0 += 1 }
            try? await release.wait(cancellable: false)
            finished.mutate { $0 += 1 }
            return Data(repeating: 9, count: 200)
        })
        let dropped = Shared<Int>(0)
        store.onFacesDropped = { dropped.mutate { $0 += 1 } }
        store.want(path, ident: PhotosRules.faceThumbIdent(42))
        await settle("in flight") { started.current == 1 }
        store.dropFaces()
        XCTAssertEqual(1, dropped.current, "the screen's decoded copies are told")
        release.open()
        await settle("the late crop answered") { finished.current == 1 }
        for _ in 0..<500 { await Task.yield() }
        XCTAssertNil(store.thumb(path), "a crop that was on its way when the drop came does not land")
        XCTAssertEqual(0, store.count)
        XCTAssertEqual(0, store.heldBytes)
        // And a face asked for afterwards is a fresh one.
        store.want(path, ident: PhotosRules.faceThumbIdent(42))
        await settle("fresh") { if case .image? = store.thumb(path) { true } else { false } }
        store.serverChanged()
        XCTAssertEqual(2, dropped.current, "a change of house drops them too")
        XCTAssertNil(store.thumb(path))
    }

    func testAFailedPictureIsRetriedOncePerVisitOrAfterAPush() async {
        let path = PhotosRules.thumbPath(libraryID: "core:pictures", path: "a.jpg", video: false)
        let ident = PhotosRules.thumbIdent(libraryID: "core:pictures", path: "a.jpg", video: false)
        let calls = Shared<Int>(0)
        let store = PhotoThumbStore(fetch: { _ in
            calls.mutate { $0 += 1 }
            throw DomovoiError.noServer
        })
        store.want(path, ident: ident)
        await settle("failed") { store.thumb(path) == .failed }
        XCTAssertEqual(1, calls.current)
        store.want(path, ident: ident)   // appears again: once more
        await settle("retried") { calls.current == 2 && store.thumb(path) == .failed }
        store.want(path, ident: ident)
        store.want(path, ident: ident)
        for _ in 0..<200 { await Task.yield() }
        XCTAssertEqual(2, calls.current, "not on every appear")
        store.beginVisit()
        store.want(path, ident: ident)
        await settle("a new visit") { calls.current == 3 && store.thumb(path) == .failed }
        store.ready([])   // an empty push names nothing
        store.want(path, ident: ident)
        for _ in 0..<200 { await Task.yield() }
        XCTAssertEqual(3, calls.current)
        store.ready([PhotosRules.faceThumbIdent(1)])   // any push: the worker is making pictures
        store.want(path, ident: ident)
        await settle("after a push") { calls.current == 4 }
    }

    func testFaceCropsGoWhenWhoIsAskingChangesOrAdminIsSignedOut() async {
        let house = House()
        house.on("GET /api/faces/face/42/thumb", String(repeating: "x", count: 200))
        let photos = PhotosModel(container: container(house), sortPlace: SavedStateBox())
        let c = photos.container
        let path = PhotosRules.faceThumbPath(42)
        photos.thumbs.want(path, ident: PhotosRules.faceThumbIdent(42))
        await settle("the crop") { if case .image? = photos.thumbs.thumb(path) { true } else { false } }
        c.personScope.update(PersonIdentity(server: server, token: "household-abc"))
        XCTAssertNil(photos.thumbs.thumb(path), "the asker changed: the crop is gone, in the same turn")
        photos.thumbs.want(path, ident: PhotosRules.faceThumbIdent(42))
        await settle("again") { if case .image? = photos.thumbs.thumb(path) { true } else { false } }
        c.personScope.update(PersonIdentity(server: server, token: "household-abc", admin: true))
        XCTAssertNil(photos.thumbs.thumb(path), "an admin sign-in, and so its sign-out, drops them")
        photos.thumbs.want(path, ident: PhotosRules.faceThumbIdent(42))
        await settle("a third") { if case .image? = photos.thumbs.thumb(path) { true } else { false } }
        c.personScope.update(PersonIdentity(server: server, token: "household-abc", admin: false))
        XCTAssertNil(photos.thumbs.thumb(path), "admin signed out: a hidden group's crops go")
    }

    // MARK: - the "Same person?" model belongs to one house and one asker (M2)

    private func mergedModel(_ house: House) async -> PhotoSameModel {
        house.on("GET /api/faces/suggestions", Self.suggestions)
        house.on("POST /api/faces/merge", #"{"undo":"u-1"}"#)
        house.on("POST /api/faces/merge/undo", #"{"restored":1}"#)
        let same = PhotoSameModel(in: container(house))
        same.start()
        await settle("the pairs") { same.pairs.count == 1 }
        return same
    }

    func testAnUndoMadeAtOneHouseIsNeverOfferedOrSentToAnother() async {
        let house = House()
        let same = await mergedModel(house)
        defer { same.stop() }
        same.yes(same.pairs[0])
        await settle("the merge") { same.undoOffer != nil }
        let other = "http://10.0.0.77:6369"
        store?.trustServer(other)
        XCTAssertEqual(true, store?.setServerURL(other))
        // The house moved: the address key tells the model, which starts over.
        lastContainer?.serverAddressChanged()
        await settle("started over") { same.generation == 1 }
        XCTAssertNil(same.undoOffer, "house A's id is not offered at house B")
        same.undoMerge()
        for _ in 0..<300 { await Task.yield() }
        XCTAssertTrue(house.lines("POST /api/faces/merge/undo").isEmpty, "and never sent there")
        XCTAssertNil(same.said)
    }

    func testAMergeAnsweringAfterTheHouseMovedOnSetsNothing() async {
        let house = House()
        let same = await mergedModel(house)
        defer { same.stop() }
        same.yes(same.pairs[0])
        same.serverChanged()   // the house moved while the answer was on its way
        await settle("sent") { !house.lines("POST /api/faces/merge").isEmpty }
        for _ in 0..<500 { await Task.yield() }
        XCTAssertNil(same.undo, "no Undo from an answer for another house")
        XCTAssertNil(same.said, "and no 'put together' either")
        XCTAssertFalse(same.busy)
    }

    func testAChangeOfAskerStartsTheModelOver() async {
        let house = House()
        let same = await mergedModel(house)
        defer { same.stop() }
        same.yes(same.pairs[0])
        await settle("the merge") { same.undoOffer != nil }
        let asked = same.generation
        // Another asker at the same house (a new household token).
        lastContainer?.personScope.update(PersonIdentity(server: server, token: "household-xyz", personID: 3))
        XCTAssertEqual(asked + 1, same.generation, "in the same turn")
        XCTAssertNil(same.undoOffer)
        same.undoMerge()
        for _ in 0..<300 { await Task.yield() }
        XCTAssertTrue(house.lines("POST /api/faces/merge/undo").isEmpty)
        // A merge answering after that change is dropped too.
        same.yes(same.pairs.first ?? FaceSuggestion())
        lastContainer?.personScope.update(PersonIdentity(server: server, token: "household-abc", personID: 4))
        for _ in 0..<500 { await Task.yield() }
        XCTAssertNil(same.undo)
    }

    func testACropAskedForJustBeforeADropCanBeAskedForAgain() async {
        let path = PhotosRules.faceThumbPath(42)
        let ident = PhotosRules.faceThumbIdent(42)
        let release = HeldGate()
        let calls = Shared<Int>(0)
        let store = PhotoThumbStore(fetch: { _ in
            calls.mutate { $0 += 1 }
            try? await release.wait(cancellable: false)
            return Data(repeating: 5, count: 200)
        })
        store.want(path, ident: ident)                  // the new page asks…
        await settle("first asked") { calls.current == 1 }
        let before = store.faceEpoch
        store.dropFaces()                               // …then the old page's drop runs
        XCTAssertEqual(before + 1, store.faceEpoch, "the view sees the epoch move and asks again")
        store.want(path, ident: ident)                  // the view's second ask loads
        await settle("second asked") { calls.current == 2 }
        release.open()
        await settle("loaded") { if case .image? = store.thumb(path) { true } else { false } }
        XCTAssertEqual(1, store.count)
    }

    func testWordsAndUndoFromAnotherHouseAreNotShownWhenTheScreenReturns() async {
        let house = House()
        let same = await mergedModel(house)
        same.yes(same.pairs[0])
        await settle("the merge") { same.undoOffer != nil && same.said != nil }
        same.stop()
        // The house changes while the screen is away (no sink is listening).
        let other = "http://10.0.0.77:6369"
        store?.trustServer(other)
        XCTAssertEqual(true, store?.setServerURL(other))
        same.start()
        defer { same.stop() }
        XCTAssertNil(same.said, "house A's words are not shown at house B")
        XCTAssertNil(same.undo)
        XCTAssertNil(same.undoOffer)
        // At the same house, nothing is lost by a stop and a start.
        let again = House()
        let kept = await mergedModel(again)
        kept.yes(kept.pairs[0])
        await settle("merged") { kept.undoOffer != nil }
        kept.stop()
        kept.start()
        defer { kept.stop() }
        XCTAssertNotNil(kept.undoOffer)
        XCTAssertNotNil(kept.said)
    }
}
