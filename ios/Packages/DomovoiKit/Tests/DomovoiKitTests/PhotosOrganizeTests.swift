import XCTest
@testable import DomovoiKit

/// Photos organizing (1.6.0): the routes, the flags, the words and the pages
/// over `/api/photos`. The twin of Android's `PhotoOrganizeModelsTest.kt`,
/// plus the pages driven against a stub house. A control shows only when the
/// answer's flag says this phone may; a shared screen or an unlinked phone
/// gets the flags false and sees none.
@MainActor
final class PhotosOrganizeTests: XCTestCase {

    private let server = "http://192.168.1.20:6369"

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    // MARK: - the wire

    func testAnAlbumsAnswerCarriesItsFlags() throws {
        let doc = try JSONDecoder().decode(PhotoAlbums.self, from: Data(#"""
        {"albums":[
          {"id":4,"name":"Beach 2024","private":false,"count":12,"can_edit":true,"can_change_items":true,"mine":true,
           "cover":{"id":7,"library_id":"core:pictures","path":"2024/a.jpg","kind":"image"}},
          {"id":5,"name":"Mine only","private":true,"count":1,"can_edit":false,"can_change_items":false,"mine":false,"cover":null},
          {"id":"bad"}
        ],"can_create":true,"can_make_private":false}
        """#.utf8))
        XCTAssertEqual(3, doc.albums.count, "a row with a wrong id is read leniently")
        XCTAssertTrue(doc.canCreate)
        XCTAssertFalse(doc.canMakePrivate)
        XCTAssertTrue(doc.albums[0].canEdit && doc.albums[0].canChangeItems && doc.albums[0].mine)
        XCTAssertEqual(7, doc.albums[0].cover?.id)
        XCTAssertEqual("c7", doc.albums[0].cover?.item.key)
        XCTAssertTrue(doc.albums[1].isPrivate)
        XCTAssertNil(doc.albums[1].cover)
        XCTAssertEqual([4], PhotosOrganizeRules.albumsToAddTo(doc).map(\.id), "only the albums this phone may add to")
        // An older or a shared screen's answer: every flag false.
        let bare = try JSONDecoder().decode(PhotoAlbums.self, from: Data(#"{"albums":[{"id":1,"name":"x"}]}"#.utf8))
        XCTAssertFalse(bare.canCreate || bare.canMakePrivate || bare.albums[0].canEdit || bare.albums[0].canChangeItems)
    }

    func testTheDetailsCarryTheHeartTheAlbumsAndMoreLikeThis() throws {
        let d = try JSONDecoder().decode(MediaDetails.self, from: Data(#"""
        {"id":9,"kind":"image","understanding":{"on":true},"favorite":true,"can_like":true,"can_organize":true,
         "liked_by":[{"id":3,"name":"Sam"},{"id":4,"name":"Alex"}],"albums":[{"id":4,"name":"Beach","private":false},
         {"id":5,"name":"Mine","private":true}],"similar":true}
        """#.utf8))
        XCTAssertEqual(9, d.id)
        XCTAssertTrue(d.favorite && d.canLike && d.canOrganize && d.similar)
        XCTAssertEqual("Liked by Sam, Alex", PhotosOrganizeRules.likedByLine(d.likedBy))
        XCTAssertEqual(["Beach", "Mine · only me"], d.albums.map { PhotosOrganizeRules.albumName($0.name, isPrivate: $0.isPrivate) })
        XCTAssertTrue(PhotosOrganizeRules.offersSimilar(d))
        var video = d
        video.kind = "video"
        XCTAssertFalse(PhotosOrganizeRules.offersSimilar(video), "a photo only")
        var off = d
        off.understandingOn = false
        XCTAssertFalse(PhotosOrganizeRules.offersSimilar(off), "hidden while understanding is off")
        var notOffered = d
        notOffered.similar = false
        XCTAssertFalse(PhotosOrganizeRules.offersSimilar(notOffered))
        // A shared screen's answer: no liked_by, no flags.
        let shared = try JSONDecoder().decode(MediaDetails.self, from: Data(#"{"id":9,"kind":"image"}"#.utf8))
        XCTAssertNil(PhotosOrganizeRules.likedByLine(shared.likedBy))
        XCTAssertFalse(shared.canLike || shared.canOrganize || shared.similar)
    }

    func testPlacesMemoriesAndMoreLikeThisAreReadLeniently() throws {
        let places = try JSONDecoder().decode(PhotoPlaces.self, from: Data(#"""
        {"places":[{"name":"Portland, Oregon, United States","count":3,"cover":{"id":1,"library_id":"l","path":"p.jpg"}}],
         "at_home":{"count":5},"no_town":2}
        """#.utf8))
        XCTAssertEqual(5, places.atHome)
        XCTAssertEqual(2, places.noTown)
        XCTAssertFalse(places.isEmpty)
        let noHome = try JSONDecoder().decode(PhotoPlaces.self, from: Data(#"{"places":[],"at_home":null,"no_town":0}"#.utf8))
        XCTAssertNil(noHome.atHome)
        XCTAssertTrue(noHome.isEmpty)

        let memories = try JSONDecoder().decode(PhotoMemories.self, from: Data(#"""
        {"date":"2026-12-04","groups":[{"year":2023,"years_ago":3,"count":14,"title":"3 years ago · Beach",
         "items":[{"id":7,"library_id":"core:pictures","path":"a.jpg","kind":"image"}]}]}
        """#.utf8))
        XCTAssertEqual(3, memories.groups[0].yearsAgo)
        XCTAssertTrue(PhotosOrganizeRules.memoryHasMore(memories.groups[0], shown: 12))
        XCTAssertFalse(PhotosOrganizeRules.memoryHasMore(memories.groups[0], shown: 14))

        let similar = try JSONDecoder().decode(SimilarPage.self, from: Data(#"""
        {"id":9,"items":[{"id":8,"library_id":"l","path":"b.jpg","kind":"image","score":900}],"has_more":false,
         "next_cursor":null,"capped":true}
        """#.utf8))
        XCTAssertTrue(similar.capped)
        XCTAssertEqual(1, similar.items.count)

        let likers = try JSONDecoder().decode(FavoritePeople.self, from: Data(#"{"people":[{"id":3,"name":"Sam","count":4}],"me":null}"#.utf8))
        XCTAssertNil(likers.me)
    }

    // MARK: - the tabs, the routes and the words

    func testTheTabsAreTheOwnersOrderAndHideWhatIsOff() {
        XCTAssertEqual([.timeline, .favorites, .albums, .folders, .people, .places],
                       PhotosOrganizeRules.tabs(facesOn: true, shared: false, placesOn: true))
        XCTAssertEqual([.timeline, .favorites, .albums, .folders],
                       PhotosOrganizeRules.tabs(facesOn: false, shared: false, placesOn: false), "places only with locations on")
        XCTAssertEqual([.timeline, .albums, .folders],
                       PhotosOrganizeRules.tabs(facesOn: true, shared: true, placesOn: true),
                       "a shared screen: no favorites, people or places")
        // The web's rule: Recognize faces on as the server says, never a shared screen.
        XCTAssertTrue(PhotosOrganizeRules.facesShown(facesEnabled: true, shared: false))
        XCTAssertFalse(PhotosOrganizeRules.facesShown(facesEnabled: false, shared: false))
        XCTAssertFalse(PhotosOrganizeRules.facesShown(facesEnabled: nil, shared: false), "a refusal or no answer: hidden")
        XCTAssertFalse(PhotosOrganizeRules.facesShown(facesEnabled: true, shared: true), "never a shared screen")
    }

    func testTheSharedWithLineSaysEditsGoOnlyWhenAddedAgain() {
        XCTAssertEqual(
            "This album is shared with The Smiths, The Joneses. Photos you add go to their house. "
                + "Edits made after sharing go to friends only when you add them again.",
            PhotosOrganizeRules.sharedWithLine(["The Smiths", "The Joneses"]))
        XCTAssertEqual(
            "This album is shared with The Smiths. Photos you add go to their house. "
                + "Edits made after sharing go to friends only when you add them again.",
            PhotosOrganizeRules.sharedWithLine(["The Smiths"]))
    }

    func testTheRoutesAreTheServers() {
        // Photos only: no kind= on any /api/photos list.
        XCTAssertEqual("/api/photos/timeline", PhotosOrganizeRules.timelinePath(month: nil))
        XCTAssertEqual("/api/photos/timeline?month=2024-07", PhotosOrganizeRules.timelinePath(month: PhotoMonth(year: 2024, month: 7)))
        XCTAssertEqual("/api/photos/months", PhotosOrganizeRules.monthsPath)
        XCTAssertEqual("/api/photos/favorites?person_id=3", PhotosOrganizeRules.favoritesPath(personID: 3))
        XCTAssertEqual("/api/photos/albums/4/items", PhotosOrganizeRules.albumItemsPath(4))
        XCTAssertEqual("/api/photos/items/7/favorite", PhotosOrganizeRules.favoritePath(7))
        XCTAssertEqual("/api/photos/places/items?name=Portland%2C%20Oregon", PhotosOrganizeRules.placeItemsPath(.town("Portland, Oregon")))
        XCTAssertEqual("/api/photos/places/items?at_home=true", PhotosOrganizeRules.placeItemsPath(.atHome))
        XCTAssertEqual("/api/photos/places/items?no_town=true", PhotosOrganizeRules.placeItemsPath(.noTown))
        XCTAssertEqual("/api/photos/memories", PhotosOrganizeRules.memoriesPath(year: nil))
        XCTAssertEqual("/api/photos/memories?year=2020", PhotosOrganizeRules.memoriesPath(year: 2020))
        XCTAssertEqual("/api/photos/items/9/similar", PhotosOrganizeRules.similarPath(9, cursor: nil))
        XCTAssertEqual("/api/photos/items/9/similar?cursor=AQID-_", PhotosOrganizeRules.similarPath(9, cursor: "AQID-_"))
        XCTAssertEqual(#"{"name":"Beach","private":true}"#,
                       String(decoding: PhotosOrganizeRules.createBody(name: "  Beach ", isPrivate: true), as: UTF8.self))
        XCTAssertEqual(80, String(decoding: PhotosOrganizeRules.createBody(name: String(repeating: "x", count: 99), isPrivate: false),
                                  as: UTF8.self).filter { $0 == "x" }.count)
        XCTAssertEqual(#"{"item_ids":[1,2]}"#, String(decoding: PhotosOrganizeRules.idsBody([1, 2]), as: UTF8.self))
    }

    func testTheWordsAreAndroids() {
        XCTAssertEqual("Only me (the photos stay in Pictures for everyone)", PhotosOrganizeRules.privateAlbumLabel)
        XCTAssertEqual("That’s the 300 closest.", PhotosOrganizeRules.similarCapped)
        XCTAssertEqual(30, PhotosOrganizeRules.similarPage)
        XCTAssertEqual("12 photos · only me", PhotosOrganizeRules.albumLine(PhotoAlbum(id: 1, name: "x", isPrivate: true, count: 12)))
        XCTAssertEqual("1 photo", PhotosOrganizeRules.albumLine(PhotoAlbum(id: 1, name: "x", count: 1)))
        XCTAssertEqual("Add this photo to an album", PhotosOrganizeRules.addTitle(1))
        XCTAssertEqual("Add 3 photos to an album", PhotosOrganizeRules.addTitle(3))
        XCTAssertEqual("2 taken out of Beach", PhotosOrganizeRules.removedLine(2, "Beach"))
        XCTAssertEqual("July 2024 (1,312)", PhotosOrganizeRules.monthChoice(PhotoMonthCount(year: 2024, month: 7, count: 1312)))
        XCTAssertEqual("like", PhotosOrganizeRules.heartLabel(false))
        XCTAssertEqual("liked", PhotosOrganizeRules.heartLabel(true))
        XCTAssertEqual("Delete the album “Beach”?", PhotosOrganizeRules.deleteAlbumTitle("Beach"))
    }

    func testFavoritesOfferMineOnlyToAPhoneThatIsSomeones() {
        let mine = FavoritePeople(people: [FavoritePerson(id: 3, name: "Sam"), FavoritePerson(id: 4, name: "Alex")], me: 3)
        XCTAssertEqual(["Mine", "Liked by Alex"], PhotosOrganizeRules.favoriteChoices(mine).map(\.label))
        XCTAssertEqual(3, PhotosOrganizeRules.favoritesWho(picked: nil, doc: mine))
        XCTAssertEqual(4, PhotosOrganizeRules.favoritesWho(picked: 4, doc: mine))
        let nobodys = FavoritePeople(people: [FavoritePerson(id: 4, name: "Alex")], me: nil)
        XCTAssertEqual(["Liked by Alex"], PhotosOrganizeRules.favoriteChoices(nobodys).map(\.label))
        XCTAssertNil(PhotosOrganizeRules.favoritesWho(picked: nil, doc: nobodys), "nobody's phone: pick someone")
    }

    func testTheHomeCardIsTheAdminsSwitchForAPairedPhoneOnly() {
        let on = PhotosSettings(memoriesOnHome: true)
        XCTAssertTrue(PhotosOrganizeRules.memoriesOnHome(on, paired: true, shared: false))
        XCTAssertFalse(PhotosOrganizeRules.memoriesOnHome(on, paired: false, shared: false), "never a guest")
        XCTAssertFalse(PhotosOrganizeRules.memoriesOnHome(on, paired: true, shared: true), "never a shared screen")
        XCTAssertFalse(PhotosOrganizeRules.memoriesOnHome(PhotosSettings(), paired: true, shared: false), "off by default")
        XCTAssertFalse(PhotosOrganizeRules.memoriesOnHome(nil, paired: true, shared: false))
    }

    func testPhotosOrganizingCarriesTheDeviceKey() {
        for path in [
            "/api/photos/timeline?month=2024-07", "/api/photos/months", "/api/photos/favorites?person_id=3",
            "/api/photos/favorites/people", "/api/photos/items/7/favorite", "/api/photos/items/7/albums",
            "/api/photos/albums", "/api/photos/albums/4", "/api/photos/albums/4/items", "/api/photos/places",
            "/api/photos/places/items?at_home=true", "/api/photos/memories?year=2020",
            "/api/photos/items/7/similar?cursor=x", "/api/photos/settings", "/api/media/items/7/details",
            "/api/media/items/details?library_id=core%3Apictures&path=a.jpg",
        ] {
            XCTAssertTrue(DeviceKeyRoutes.carries(path), path)
        }
        XCTAssertFalse(DeviceKeyRoutes.carries("/api/photosx"))
        XCTAssertFalse(DeviceKeyRoutes.carries("/api/media/itemsx/7"))
        XCTAssertFalse(DeviceKeyRoutes.carries("/api/images/thumb?library_id=core%3Apictures&path=a.jpg"))
    }

    // MARK: - the pages, against a stub house

    /// What the house answers, by method and path (query included), and
    /// what it was asked.
    private final class House: Sendable {
        let answers = Shared<[String: (status: Int, body: String)]>([:])
        let asked = Shared<[(line: String, body: String)]>([])

        func on(_ line: String, _ body: String, status: Int = 200) {
            answers.mutate { $0[line] = (status, body) }
        }

        func lines(_ prefix: String) -> [String] { asked.current.map(\.line).filter { $0.hasPrefix(prefix) } }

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
                let body = StubURLProtocol.recorded.last?.httpBody.flatMap { String(data: $0, encoding: .utf8) } ?? ""
                asked.mutate { $0.append((line, body)) }
                let all = answers.current
                // The exact line first, then the path alone (a page's `limit`).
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
        for _ in 0..<settleYieldLimit {
            if done() { return }
            await Task.yield()
        }
        XCTFail("\(what) never settled", file: file, line: line)
    }

    private static let hits = #"{"items":[{"id":7,"library_id":"core:pictures","path":"a.jpg","kind":"image","taken_at":"2024-07-04T12:00:00Z"}],"has_more":false,"next_cursor":null}"#

    func testTheTimelineIsByDateTakenAndTheMonthJumpStartsItThere() async {
        let house = House()
        house.on("GET /api/media-understanding", #"{"settings":{"enabled":false,"places":false},"progress":{"photos":{"total":3}}}"#)
        // Photos only: a video the house sends anyway is left off.
        house.on("GET /api/photos/timeline", Self.hitsAndAVideo)
        house.on("GET /api/photos/months", #"{"months":[{"year":2024,"month":7,"count":2},{"year":2024,"month":6,"count":1}]}"#)
        house.on("GET /api/photos/albums", #"{"albums":[],"can_create":false,"can_make_private":false}"#)
        let photos = PhotosModel(container: container(house))
        photos.start()
        defer { photos.stop() }
        await settle("the timeline") { photos.timeline.state.items.count == 2 }
        XCTAssertEqual(["i7"], photos.items.map(\.key), "the video is not on the Timeline")
        XCTAssertTrue(house.lines("GET /api/photos/timeline").contains { $0.hasPrefix("GET /api/photos/timeline?limit=") },
                      "by date taken, not the search")
        XCTAssertTrue(house.lines("GET /api/media/search").isEmpty)
        await settle("the months") { photos.monthJump.count == 2 }
        XCTAssertFalse(photos.understandingOn)
        XCTAssertFalse(photos.canAddToAlbums, "can_create false: no select bar")
        XCTAssertEqual(["timeline", "favorites", "albums", "folders"], photos.tabs, "faces off: no people; locations off: no places")

        photos.pick(month: PhotoMonth(year: 2024, month: 6))
        await settle("the jump") { house.lines("GET /api/photos/timeline?month=2024-06").count == 1 }

        // A search goes to the search route, and the month jump is not offered.
        photos.typed("dog")
        photos.search()
        await settle("the search") { !house.lines("GET /api/media/search?q=dog").isEmpty }
        XCTAssertTrue(photos.monthJump.isEmpty)
        XCTAssertTrue(house.lines("GET /api/media/search?q=dog").allSatisfy { $0.contains("&kind=image") }, "the search asks for photos")
        // No kind= on the /api/photos lists.
        XCTAssertTrue(house.lines("GET /api/photos").allSatisfy { !$0.contains("kind=") }, "\(house.lines("GET /api/photos"))")
    }

    private static let hitsAndAVideo = #"{"items":[{"id":7,"library_id":"core:pictures","path":"a.jpg","kind":"image","taken_at":"2024-07-04T12:00:00Z"},{"id":8,"library_id":"core:pictures","path":"clip.mp4","kind":"video","taken_at":"2024-07-03T12:00:00Z"}],"has_more":false,"next_cursor":null}"#

    func testPeopleIsATabOfPhotosOnlyWhileTheHouseSaysFacesAreOn() async {
        // Understanding off: People still shows while faces are on (the web's rule).
        let on = #"{"settings":{"enabled":false,"faces":true,"places":false},"progress":{"photos":{"total":3}}}"#
        // On: People is a tab, beside the others.
        let house = House()
        house.on("GET /api/media-understanding", on)
        house.on("GET /api/faces/status", #"{"enabled":true,"models_ready":true}"#)
        house.on("GET /api/faces/people", #"{"people":[],"groups":[]}"#)
        let photos = PhotosModel(container: container(house))
        photos.start()
        defer { photos.stop() }
        await settle("faces on") { photos.tabs.contains("people") }
        XCTAssertEqual(PhotosRules.subtitle, photos.subtitle)
        photos.pick(tab: "people")
        XCTAssertEqual(PhotosRules.peopleSubtitle, photos.subtitle)
        // A shared screen: no People, and faces aren't asked for.
        photos.setSharedScreen(true)
        await settle("shared") { !photos.tabs.contains("people") }
        XCTAssertEqual("timeline", photos.shownTab)

        // A refusal means hidden.
        let refused = House()
        refused.on("GET /api/media-understanding", on)
        refused.on("GET /api/faces/status", #"{"detail":"Not allowed"}"#, status: 403)
        let guest = PhotosModel(container: container(refused))
        guest.start()
        defer { guest.stop() }
        await settle("the answers") { guest.understanding.data != nil && !refused.lines("GET /api/faces/status").isEmpty }
        for _ in 0..<50 { await Task.yield() }
        XCTAssertFalse(guest.tabs.contains("people"), "a refusal hides People")
    }

    func testThereIsNoFacesEntryAndASavedBarNamingOneDropsIt() {
        XCTAssertNil(Route(rawValue: "Faces"))
        XCTAssertNil(routeForNavKey("faces"))
        XCTAssertEqual([.home, .music], PhoneBar.decode(#"["Home","Faces","Music"]"#))
    }

    func testOpenFullSizeFetchesNothingForAPictureOverTheLimitOrOfNoKnownSize() async {
        let house = House()
        house.on("GET /api/media/items/21/details",
                 #"{"id":21,"kind":"image","size_bytes":83886080,"understanding":{"on":true},"albums":[]}"#)
        house.on("GET /api/media/items/22/details",
                 #"{"id":22,"kind":"image","understanding":{"on":true},"albums":[]}"#)
        house.on("GET /api/media/items/23/details",
                 #"{"id":23,"kind":"image","size_bytes":2048,"understanding":{"on":true},"albums":[]}"#)
        // The house's own pictures (none received): with ios-calls' rule only
        // such a picture is ever opened, so the size rule is what's left to test.
        for id in [21, 22, 23] {
            house.on("GET /api/photos/items/\(id)/albums", #"{"albums":[],"received":null}"#)
        }
        let c = container(house)
        var results: [Int64: Data?] = [:]
        for id in [21, 22, 23] as [Int64] {
            let item = PhotoItem(key: "i\(id)", id: id, libraryID: "l", path: "p\(id).jpg", name: "p\(id).jpg", video: false)
            let details = PhotoDetailsModel(item: item, in: c)
            details.start()
            await settle("the details") { details.details != nil }
            await details.loadSharing()
            XCTAssertTrue(details.canOpenFullSize)
            results[id] = await details.fullSize()
            details.stop()
        }
        XCTAssertNil(results[21] ?? nil, "80 MB is over the limit")
        XCTAssertNil(results[22] ?? nil, "no size said is not loaded into memory either")
        XCTAssertNotNil(results[23] ?? nil, "a small picture still opens")
        let raws = house.lines("GET /api/images/raw")
        XCTAssertEqual(raws.count, 1, "only the small one was fetched: \(raws)")
        XCTAssertTrue(raws.first?.contains("p23.jpg") == true)
    }

    func testAVideosDetailsOfferNoHeartAndNoAlbum() async {
        let house = House()
        // Even from a house that still says yes, a video gets neither.
        house.on("GET /api/media/items/8/details",
                 #"{"id":8,"kind":"video","understanding":{"on":true},"favorite":false,"can_like":true,"can_organize":true,"albums":[]}"#)
        let item = PhotoItem(key: "i8", id: 8, libraryID: "l", path: "clip.mp4", name: "clip.mp4", video: true)
        let details = PhotoDetailsModel(item: item, in: container(house))
        details.start()
        defer { details.stop() }
        await settle("the details") { details.details != nil }
        XCTAssertFalse(details.offersHeart)
        XCTAssertFalse(details.offersAddToAlbum)
        let said = await details.heart()
        XCTAssertNil(said)
        XCTAssertTrue(house.lines("PUT").isEmpty, "no heart is sent for a video")
    }

    // MARK: - a friend's picture is never decoded here (security round 8)

    private func fullSizeCase(_ house: House, id: Int64 = 21) -> PhotoDetailsModel {
        house.on("GET /api/media/items/\(id)/details",
                 // A known size under the in-memory limit (an unknown one is saved, not opened).
                 #"{"id":21,"kind":"image","size_bytes":200,"understanding":{"on":false},"albums":[]}"#)
        house.on("GET /api/images/raw", String(repeating: "x", count: 200))
        let item = PhotoItem(key: "i\(id)", id: id, libraryID: "l", path: "a.jpg", name: "a.jpg", video: false)
        return PhotoDetailsModel(item: item, in: container(house))
    }

    func testAReceivedPictureNeverOpensFullSizeAndItsBytesAreNeverFetched() async {
        let house = House()
        house.on("GET /api/photos/items/21/albums",
                 #"{"albums":[],"received":{"friend_name":"The Smiths","can_copy":true}}"#)
        let details = fullSizeCase(house)
        details.start()
        defer { details.stop() }
        await settle("the details") { details.details != nil }
        await details.loadSharing()
        XCTAssertNotNil(details.received)
        XCTAssertFalse(details.canOpenFullSize)
        let bytes = await details.fullSize()
        XCTAssertNil(bytes)
        XCTAssertTrue(house.lines("GET /api/images/raw").isEmpty, "the original is not even fetched")
    }

    func testFullSizeStaysClosedUntilTheHouseSaidTheyAreNotReceived() async {
        let house = House()
        house.on("GET /api/photos/items/21/albums", #"{"detail":"nope"}"#, status: 500)
        let details = fullSizeCase(house)
        details.start()
        defer { details.stop() }
        await settle("the details") { details.details != nil }
        XCTAssertFalse(details.canOpenFullSize, "the question is not answered yet")
        await details.loadSharing()
        XCTAssertFalse(details.sharingKnown)
        XCTAssertFalse(details.canOpenFullSize, "a failed read is not 'not received'")
        let bytes = await details.fullSize()
        XCTAssertNil(bytes)
        XCTAssertTrue(house.lines("GET /api/images/raw").isEmpty)
    }

    func testAPictureTheHouseSaysIsItsOwnOpensFullSize() async {
        let house = House()
        house.on("GET /api/photos/items/21/albums", #"{"albums":[],"received":null}"#)
        let details = fullSizeCase(house)
        details.start()
        defer { details.stop() }
        await settle("the details") { details.details != nil }
        await details.loadSharing()
        XCTAssertTrue(details.canOpenFullSize)
        let bytes = await details.fullSize()
        XCTAssertEqual(200, bytes?.count)
    }

    /// IOS-FIXES-7: the catalogue says 200 bytes, the body is bigger than
    /// the cap: the capped stream aborts and nothing comes back.
    func testFullSizeBodyOverTheCapIsDroppedEvenWhenTheCatalogueSizeLiesSmall() async {
        let house = House()
        house.on("GET /api/photos/items/21/albums", #"{"albums":[],"received":null}"#)
        let details = fullSizeCase(house)
        details.fullSizeCap = 100
        details.start()
        defer { details.stop() }
        await settle("the details") { details.details != nil }
        await details.loadSharing()
        XCTAssertTrue(details.canOpenFullSize)
        XCTAssertFalse(details.fullSizeTooBig, "the catalogue said 200 bytes")
        let bytes = await details.fullSize()
        XCTAssertNil(bytes, "200 bytes arrived against a cap of 100")
    }

    func testTheFilesPictureReaderRefusesAReceivedFileWithoutFetching() async {
        let asked = Shared(0)
        let entry = FileEntry(name: "a.png", rel: "From Smiths/a.png", size: 10, kind: "image", fromFriend: "Smiths")
        let reader = FileImageModel(entry: entry) { _ in
            asked.set(asked.current + 1)
            return Data(count: 200)
        }
        reader.read(from: "documents")
        await Task.yield()
        XCTAssertEqual(0, asked.current)
        XCTAssertEqual(.failed(FriendPictureStrings.cantShow), reader.load)
    }

    // MARK: - R8F IOS-FIXES-1: no "open full size" without a catalogue id

    func testAnUncataloguedPictureNeverOffersOpenFullSizeAndSaysWhy() async {
        let house = House()
        house.on("GET /api/media/items/details", #"{"detail":"not catalogued yet"}"#, status: 404)
        house.on("GET /api/images/raw", String(repeating: "x", count: 200))
        let item = PhotoItem(key: "flib/a.jpg", id: nil, libraryID: "lib", path: "a.jpg", name: "a.jpg", video: false)
        let details = PhotoDetailsModel(item: item, in: container(house))
        details.start()
        defer { details.stop() }
        await settle("the answer") { details.notCatalogued }
        XCTAssertFalse(details.canOpenFullSize)
        XCTAssertEqual(details.cantOpenFullSizeLine,
                       "Domovoi hasn’t looked at this picture yet, so it can’t be opened here.")
        let bytes = await details.fullSize()
        XCTAssertNil(bytes)
        XCTAssertTrue(house.lines("GET /api/images/raw").isEmpty, "nothing is fetched")
    }

    func testAFolderPictureWithNoDetailsYetOffersNothing() {
        let house = House()
        let item = PhotoItem(key: "flib/a.jpg", id: nil, libraryID: "lib", path: "a.jpg", name: "a.jpg", video: false)
        let details = PhotoDetailsModel(item: item, in: container(house))
        XCTAssertFalse(details.canOpenFullSize, "not catalogued is no longer a yes")
    }

    func testAFriendsFolderPictureCarriesTheMarkAndNeverOpens() async {
        let entry = try! JSONDecoder().decode(
            FolderEntry.self,
            from: Data(#"{"name":"a.jpg","rel":"From Smiths/a.jpg","kind":"image","from_friend":"The Smiths"}"#.utf8))
        XCTAssertEqual(entry.fromFriend, "The Smiths")
        let item = entry.item(libraryID: "lib")
        XCTAssertEqual(item.friendMark, "From The Smiths", "the same words as a Files row")
        XCTAssertEqual(item.friendMark, FileEntry(name: "a.jpg", rel: "x", fromFriend: "The Smiths").receivedFrom)
        let own = try! JSONDecoder().decode(FolderEntry.self, from: Data(#"{"name":"b.jpg","rel":"b.jpg","kind":"image"}"#.utf8))
        XCTAssertNil(own.item(libraryID: "lib").friendMark)
        // Even a catalogued, answered-"not received" copy never opens when the listing marked it.
        let house = House()
        house.on("GET /api/media/items/details", #"{"id":21,"kind":"image","size_bytes":200,"understanding":{"on":false},"albums":[]}"#)
        house.on("GET /api/photos/items/21/albums", #"{"albums":[],"received":null}"#)
        let details = PhotoDetailsModel(item: item, in: container(house))
        details.start()
        defer { details.stop() }
        await settle("the details") { details.details != nil }
        await details.loadSharing()
        XCTAssertFalse(details.canOpenFullSize)
        XCTAssertNotNil(details.cantOpenFullSizeLine)
    }

    func testAVideoRefusedWith422SaysTheHousesWords() async {
        let house = House()
        house.on("GET /api/media/items/9/details",
                 #"{"id":9,"kind":"image","understanding":{"on":true},"favorite":false,"can_like":true,"can_organize":true,"albums":[]}"#)
        house.on("PUT /api/photos/items/9/favorite", #"{"detail":"Only photos can be hearted"}"#, status: 422)
        house.on("GET /api/photos/albums", #"{"albums":[{"id":4,"name":"Beach","can_change_items":true}],"can_create":true}"#)
        house.on("POST /api/photos/albums/4/items", #"{"detail":"Only photos go in albums"}"#, status: 422)
        let c = container(house)
        let item = PhotoItem(key: "i9", id: 9, libraryID: "l", path: "a.jpg", name: "a.jpg", video: false)
        let details = PhotoDetailsModel(item: item, in: c)
        details.start()
        defer { details.stop() }
        await settle("the details") { details.details != nil }
        let refused = await details.heart()
        XCTAssertEqual("Only photos can be hearted", refused)

        let add = PhotoAddToAlbumModel(ids: [9], in: c)
        add.start()
        defer { add.stop() }
        await settle("the albums") { !add.albums.isEmpty }
        let added = await add.add(to: add.albums[0])
        XCTAssertNil(added)
        XCTAssertEqual("Only photos go in albums", add.error)
    }

    func testAnAlbumPageOffersOnlyWhatItsFlagsSayAndTakesPhotosOut() async {
        let house = House()
        house.on("GET /api/photos/albums/4?limit=1",
                 #"{"album":{"id":4,"name":"Beach","private":false,"count":1,"can_edit":false,"can_change_items":true,"mine":false}}"#)
        house.on("GET /api/photos/albums/4", #"{"album":{"id":4,"name":"Beach"},"items":[{"id":7,"library_id":"l","path":"a.jpg","kind":"image"}],"has_more":false}"#)
        house.on("DELETE /api/photos/albums/4/items", #"{"removed":1,"album":{"id":4,"name":"Beach"}}"#)
        let page = PhotoAlbumPageModel(albumID: 4, in: container(house))
        page.start()
        defer { page.stop() }
        await settle("the album") { page.album != nil && page.items.state.items.count == 1 }
        XCTAssertFalse(page.album!.canEdit)
        XCTAssertEqual(PhotosOrganizeRules.albumEmptyCanAdd, page.emptyLine)
        // can_edit false: a rename or a delete is not even sent.
        page.rename("Sea")
        page.delete()
        XCTAssertTrue(house.lines("PATCH").isEmpty && house.lines("DELETE /api/photos/albums/4").isEmpty)

        page.selection.start()
        page.selection.toggle(7)
        page.removeSelected()
        await settle("the take-out") { page.busy == false && !house.lines("DELETE /api/photos/albums/4/items").isEmpty }
        await settle("said") { page.takeSaid() == "1 taken out of Beach" }
        XCTAssertEqual(#"{"item_ids":[7]}"#, house.asked.current.first { $0.line == "DELETE /api/photos/albums/4/items" }?.body)
        XCTAssertFalse(page.selection.selecting, "select mode ends after the take-out")
    }

    func testAnAlbumThatIsGoneSaysSo() async {
        let house = House()
        house.on("GET /api/photos/albums/9?limit=1", #"{"detail":"no such album"}"#, status: 404)
        house.on("GET /api/photos/albums/9", #"{"detail":"no such album"}"#, status: 404)
        let page = PhotoAlbumPageModel(albumID: 9, in: container(house))
        page.start()
        defer { page.stop() }
        await settle("the 404") { page.missing }
        XCTAssertNil(page.album)
    }

    func testMoreLikeThisLoadsThirtyAtATimeOnlyWhenAsked() async {
        let house = House()
        let first = (0..<30).map { #"{"id":\#($0 + 100),"library_id":"l","path":"p\#($0).jpg","kind":"image","score":500}"# }
        house.on("GET /api/photos/items/9/similar",
                 #"{"id":9,"items":[\#(first.joined(separator: ","))],"has_more":true,"next_cursor":"AAA","capped":false}"#)
        house.on("GET /api/photos/items/9/similar?cursor=AAA",
                 #"{"id":9,"items":[{"id":300,"library_id":"l","path":"z.jpg","kind":"image"}],"has_more":false,"next_cursor":null,"capped":true}"#)
        let similar = PhotoSimilarModel(itemID: 9, in: container(house))
        similar.start()
        await settle("the first page") { similar.loaded && !similar.loading }
        XCTAssertEqual(30, similar.items.count)
        XCTAssertTrue(similar.hasMore)
        XCTAssertFalse(similar.capped)
        XCTAssertEqual(1, house.lines("GET /api/photos/items/9/similar").count, "no second page on its own")
        similar.loadMore()
        await settle("load more") { similar.items.count == 31 && !similar.loading }
        XCTAssertTrue(similar.capped, "That's the 300 closest.")
        XCTAssertFalse(similar.hasMore)
    }

    func testMoreLikeThisOffSaysSo() async {
        let house = House()
        house.on("GET /api/photos/items/9/similar", #"{"detail":"More like this needs Understand photos and videos and AI features on."}"#, status: 409)
        let similar = PhotoSimilarModel(itemID: 9, in: container(house))
        similar.start()
        await settle("the refusal") { similar.failedFirst }
        XCTAssertEqual("More like this needs Understand photos and videos and AI features on.", similar.error)
    }

    func testFavoritesOfAPhoneThatIsNobodysAskNothingUntilSomeoneIsPicked() async {
        let house = House()
        house.on("GET /api/photos/favorites/people", #"{"people":[{"id":4,"name":"Alex","count":2}],"me":null}"#)
        house.on("GET /api/photos/favorites", Self.hits)
        let favorites = PhotoFavoritesModel(in: container(house))
        favorites.start()
        defer { favorites.stop() }
        await settle("the people") { favorites.people.data != nil }
        XCTAssertNil(favorites.who, "pick someone")
        XCTAssertTrue(house.lines("GET /api/photos/favorites?").isEmpty)
        favorites.pick(4)
        await settle("Alex's") { favorites.items.state.items.count == 1 }
        XCTAssertEqual(1, house.lines("GET /api/photos/favorites?person_id=4").count, "\(house.asked.current.map(\.line))")
        XCTAssertEqual("nothing liked by Alex yet", favorites.empty?.title)
    }

    func testTheHeartIsOfferedOnlyWithCanLikeAndSaysWhoLikedIt() async {
        let house = House()
        house.on("GET /api/media/items/9/details",
                 #"{"id":9,"kind":"image","understanding":{"on":true},"favorite":false,"can_like":true,"can_organize":false,"liked_by":[],"albums":[],"similar":false}"#)
        house.on("PUT /api/photos/items/9/favorite", #"{"id":9,"favorite":true,"liked_by":[{"id":3,"name":"Sam"}]}"#)
        let item = PhotoItem(key: "i9", id: 9, libraryID: "l", path: "a.jpg", name: "a.jpg", video: false)
        let details = PhotoDetailsModel(item: item, in: container(house))
        details.start()
        defer { details.stop() }
        await settle("the details") { details.details != nil }
        XCTAssertTrue(details.offersHeart)
        XCTAssertFalse(details.offersAddToAlbum, "can_organize false: no add to album")
        XCTAssertFalse(details.offersSimilar)
        let refused = await details.heart()
        XCTAssertNil(refused)
        XCTAssertTrue(details.favorite)
        XCTAssertEqual("Liked by Sam", details.likedByLine)
    }

    func testWithUnderstandingOffTagsAndBlankRowsAreHidden() async {
        let house = House()
        house.on("GET /api/media/items/9/details",
                 #"{"id":9,"kind":"image","understanding":{"on":false,"faces_shown":true},"might_show":"  ","tags":["dog"],"text":"","faces":[]}"#)
        let item = PhotoItem(key: "i9", id: 9, libraryID: "l", path: "a.jpg", name: "a.jpg", video: false)
        let details = PhotoDetailsModel(item: item, in: container(house))
        details.start()
        defer { details.stop() }
        await settle("the details") { details.details != nil }
        XCTAssertNil(details.caption)
        XCTAssertNil(details.tagsLine, "tags hidden while understanding is off")
        XCTAssertNil(details.textLine)
        XCTAssertFalse(details.showsPeople, "faces hidden while understanding is off")
        XCTAssertFalse(details.offersHeart, "no can_like: no heart")
    }

    func testTheHomeCardAsksNothingOnASharedScreenOrForAGuest() async {
        let house = House()
        house.on("GET /api/photos/settings", #"{"memories_on_home":true}"#)
        house.on("GET /api/photos/memories",
                 #"{"date":"2026-12-04","groups":[{"year":2023,"years_ago":3,"count":9,"title":"3 years ago","items":[{"id":7,"library_id":"l","path":"a.jpg","kind":"image"},{"id":8,"library_id":"l","path":"b.jpg","kind":"image"},{"id":9,"library_id":"l","path":"c.jpg","kind":"image"},{"id":10,"library_id":"l","path":"d.jpg","kind":"image"},{"id":11,"library_id":"l","path":"e.jpg","kind":"image"},{"id":12,"library_id":"l","path":"f.jpg","kind":"image"},{"id":13,"library_id":"l","path":"g.jpg","kind":"image"}]}]}"#)
        let c = container(house)
        let shared = PhotoMemoriesModel(in: c, homeCard: true)
        shared.start(paired: true, shared: true)
        let guest = PhotoMemoriesModel(in: c, homeCard: true)
        guest.start(paired: false, shared: false)
        await settle("both answered") { shared.settings.answered && guest.settings.answered }
        XCTAssertTrue(shared.groups.isEmpty && guest.groups.isEmpty)
        XCTAssertTrue(house.lines("GET /api/photos").isEmpty, "a shared screen or a guest asks nothing")

        let home = PhotoMemoriesModel(in: c, homeCard: true)
        home.start(paired: true, shared: false)
        defer { home.stop(); shared.stop(); guest.stop() }
        await settle("the card") { home.groups.count == 1 }
        XCTAssertEqual(PhotosOrganizeRules.homeMemoriesShown, home.items(home.groups[0]).count, "six on Home")
        XCTAssertFalse(home.offersSeeAll(home.groups[0]), "no see all on Home")
    }
}
