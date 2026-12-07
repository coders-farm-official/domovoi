import XCTest
@testable import DomovoiKit

/// Photos (1.6.0): the dashboard's words, routes and rules, as the phone has
/// them. The twin of Android 1ff2f0d7's `PhotosModelsTest.kt`, case for case,
/// with the thumbnail store's limits and its wait for the worker's push.
final class PhotosTests: XCTestCase {

    private let utc = TimeZone(identifier: "UTC")!

    func testASearchPageIsReadAsTheDashboardReadsIt() throws {
        let page = try JSONDecoder().decode(Page<MediaHit>.self, from: Data(#"""
        {"query":{"words":[]},"items":[
            {"id":7,"library_id":"core:pictures","path":"2024/beach.jpg","name":"beach.jpg","kind":"image",
             "analysed":true,"taken_at":"2024-07-04T12:00:00+00:00","date_from":"photo","might_show":"a dog on a beach",
             "tags":["dog","beach"],"text":null,"score":1.0},
            {"id":8,"library_id":"core:videos","path":"party.mp4","kind":"video","analysed":false,"state":"running",
             "at_s":42.5}
           ],"more":true,"has_more":true,"next_cursor":"40"}
        """#.utf8))
        XCTAssertTrue(page.hasMore(loadedBefore: 0))
        XCTAssertEqual("40", page.nextCursor)
        let photo = page.items[0].item
        let video = page.items[1].item
        XCTAssertEqual("i7", photo.key)
        XCTAssertFalse(photo.video)
        XCTAssertEqual("a dog on a beach", photo.mightShow)
        XCTAssertTrue(video.video)
        XCTAssertEqual("party.mp4", video.name)
        XCTAssertEqual(42.5, video.atS)
        // Photos only: a video the server sends anyway is left off.
        XCTAssertEqual(["i7"], PhotosRules.photosOnly(page.items).map(\.key))
    }

    func testATileIsThePictureAndItsDateOnly() {
        // Owner, 2026-12-06: no caption and no "not looked at yet" on a tile,
        // only its date (the description stays in the details).
        var base = PhotoItem(key: "k", id: 1, libraryID: "core:pictures", path: "a.jpg", name: "a.jpg", video: false,
                             takenAt: "2024-07-04T12:00:00Z", mightShow: "a dog", analysed: false)
        XCTAssertEqual("Jul 4, 2024", PhotosRules.tileDate(base, in: utc))
        base.takenAt = nil
        XCTAssertNil(PhotosRules.tileDate(base, in: utc), "no date: an empty line, never the caption")
        XCTAssertEqual("waiting to be looked at", PhotosRules.stateWords("pending"))
        XCTAssertEqual("looked at", PhotosRules.stateWords("done"))
        XCTAssertEqual("Might show: a cat", PhotosRules.mightShow("a cat"))
    }

    func testTheTimelineIsCutWhereTheMonthChanges() {
        func at(_ day: String?, _ n: Int) -> PhotoItem {
            PhotoItem(key: "k\(n)", id: Int64(n), libraryID: "l", path: "p\(n)", name: "p\(n)", video: false, takenAt: day)
        }
        let items = [at("2024-07-30T10:00:00Z", 1), at("2024-07-02T10:00:00Z", 2), at("2024-06-15T10:00:00Z", 3), at(nil, 4)]
        let runs = PhotosRules.monthRuns(items, byMonth: true, in: utc)
        XCTAssertEqual([PhotoMonth(year: 2024, month: 7), PhotoMonth(year: 2024, month: 6), nil], runs.map(\.month))
        XCTAssertEqual([2, 1, 1], runs.map(\.items.count))
        XCTAssertEqual("July 2024", PhotosRules.monthLabel(runs[0].month))
        XCTAssertEqual("no date", PhotosRules.monthLabel(nil))
        // A search lists by how well it matched: one run, no headings.
        XCTAssertEqual(1, PhotosRules.monthRuns(items, byMonth: false).count)
        XCTAssertEqual([], PhotosRules.monthRuns([], byMonth: true))
    }

    func testTheRoutesAreTheDashboards() {
        // Photos only: the search always asks for photos.
        XCTAssertEqual("/api/media/search?q=dog%20at%20the%20beach&kind=image", PhotosRules.searchPath(" dog at the beach "))
        XCTAssertEqual("/api/media/search?q=&kind=image", PhotosRules.searchPath(""))
        let long = PhotosRules.searchPath(String(repeating: "x", count: 400))
        XCTAssertEqual(300, long.components(separatedBy: "q=")[1].components(separatedBy: "&")[0].count)
        XCTAssertEqual(
            "/api/images/thumb?library_id=core%3Apictures&path=2024%2Fa%20b.jpg&size=m",
            PhotosRules.thumbPath(libraryID: "core:pictures", path: "2024/a b.jpg", video: false)
        )
        XCTAssertEqual("/api/videos/poster?library_id=core%3Avideos&path=x.mp4",
                       PhotosRules.thumbPath(libraryID: "core:videos", path: "x.mp4", video: true))
        let byID = PhotoItem(key: "k", id: 9, libraryID: "core:pictures", path: "a.jpg", name: "a.jpg", video: false)
        XCTAssertEqual("/api/media/items/9/details", PhotosRules.detailsPath(byID))
        let byFile = PhotoItem(key: "k", id: nil, libraryID: "core:pictures", path: "a.jpg", name: "a.jpg", video: false)
        XCTAssertEqual("/api/media/items/details?library_id=core%3Apictures&path=a.jpg", PhotosRules.detailsPath(byFile))
        XCTAssertEqual("/api/media/items/9/details?frames_from=100",
                       PhotosRules.morePath("/api/media/items/9/details", frames: true, from: 100))
        XCTAssertEqual("/api/media/items/details?library_id=l&path=p&segments_from=200",
                       PhotosRules.morePath("/api/media/items/details?library_id=l&path=p", frames: false, from: 200))
        XCTAssertTrue(PhotosRules.folderPath("Trips/2024", deviceID: "dev-1")
            .hasPrefix("/api/files/browse?library_id=core%3Apictures&path=Trips%2F2024"))
        XCTAssertTrue(PhotosRules.folderPath("", deviceID: "dev-1").hasSuffix("&sort=newest"))
        // A photo shares as its original, a video as its file: never an address.
        XCTAssertEqual("/api/images/raw?library_id=core%3Apictures&path=a.jpg", PhotosRules.sharePath(byID))
        let film = PhotoItem(key: "v", id: 2, libraryID: "core:videos", path: "x.mp4", name: "x.mp4", video: true)
        XCTAssertEqual("/api/files/download?library_id=core%3Avideos&path=x.mp4", PhotosRules.sharePath(film))
    }

    func testAThumbnailWaitsForTheWorkersPush() {
        let payload: [String: Any] = ["items": [
            ["kind": "thumb", "library_id": "core:pictures", "path": "a.jpg", "size": "m"],
            ["kind": "poster", "library_id": "core:videos", "path": "b.mp4"],
            ["kind": "cover", "library_id": "x", "path": "y"],
        ]]
        XCTAssertEqual(
            [PhotosRules.thumbIdent(libraryID: "core:pictures", path: "a.jpg", video: false),
             PhotosRules.thumbIdent(libraryID: "core:videos", path: "b.mp4", video: true)],
            PhotosRules.readyIdents(payload)
        )
        XCTAssertNotEqual(PhotosRules.thumbIdent(libraryID: "l", path: "a.jpg", video: false, size: "m"),
                          PhotosRules.thumbIdent(libraryID: "l", path: "a.jpg", video: false, size: "xl"))
        XCTAssertEqual([], PhotosRules.readyIdents(nil))
    }

    func testProgressAndEmptyWordsFollowTheDashboard() {
        let off = MediaUnderstanding(settings: MuSettings(enabled: false))
        XCTAssertTrue(PhotosRules.progressLine(off, admin: false)!.hasSuffix("An admin turns it on in Settings."))
        XCTAssertTrue(PhotosRules.progressLine(off, admin: true)!.contains("Turn it on in"))
        let going = MediaUnderstanding(
            settings: MuSettings(enabled: true),
            progress: MuProgress(photos: MuKind(total: 1000, done: 200, left: 800), videos: MuKind(total: 10, done: 10))
        )
        // Photos only: the page counts the photos it lists, not the videos.
        XCTAssertEqual(MuKind(total: 1000, done: 200, left: 800), PhotosRules.totals(going))
        XCTAssertTrue(PhotosRules.progressLine(going, admin: false)!.hasPrefix("200 of 1,000 looked at so far."))
        let videosOnly = MediaUnderstanding(settings: MuSettings(enabled: true), progress: MuProgress(videos: MuKind(total: 4)))
        XCTAssertEqual(0, PhotosRules.totals(videosOnly).total, "videos alone: no photos to list")
        let done = MediaUnderstanding(settings: MuSettings(enabled: true), progress: MuProgress(photos: MuKind(total: 5, done: 5)))
        XCTAssertNil(PhotosRules.progressLine(done, admin: false))
        // Off, the house still lists them by date (the dashboard's words).
        XCTAssertEqual("no photos found yet", PhotosRules.notReady(off, admin: false).title)
        XCTAssertTrue(PhotosRules.notReady(off, admin: false).line.contains("Videos are on the Videos page."))
        XCTAssertTrue(PhotosRules.notReady(off, admin: false).line.contains("an admin turns it on in Settings"))
        XCTAssertTrue(PhotosRules.notReady(off, admin: true).line.contains("; turn it on in Settings"))
        XCTAssertEqual("no photos found yet", PhotosRules.notReady(done, admin: false).title)
        XCTAssertTrue(PhotosRules.notReady(done, admin: false).line.contains("Videos are on the Videos page"))
        XCTAssertEqual("nothing found", PhotosRules.emptyGrid(searched: true).title)
        XCTAssertEqual("no photos yet", PhotosRules.emptyGrid(searched: false).title)
        XCTAssertEqual("Put them in the Pictures library. Videos are on the Videos page.", PhotosRules.emptyGrid(searched: false).line)
        XCTAssertEqual("your photos, by what is in them and when", PhotosRules.subtitle)
        for words in [PhotosRules.notReady(off, admin: true), PhotosRules.notReady(done, admin: true),
                      PhotosRules.emptyGrid(searched: false)] {
            XCTAssertFalse(words.title.contains("videos"), words.title)
        }
    }

    func testAFaceIsCutFromItsPhotoWithAMargin() {
        let whole = PhotosRules.faceCrop([])
        XCTAssertEqual(1.0, whole.scaleX, accuracy: 1e-9)
        XCTAssertEqual(0.0, whole.offsetX, accuracy: 1e-9)
        // A face in the middle, a tenth of the picture: 0.17 of it with the margin.
        let c = PhotosRules.faceCrop([0.45, 0.45, 0.1, 0.1])
        XCTAssertEqual(1 / 0.17, c.scaleX, accuracy: 1e-6)
        XCTAssertEqual(0.415 / 0.17, c.offsetX, accuracy: 1e-6)
        // At the edge, the crop stays inside the picture.
        XCTAssertEqual(0.0, PhotosRules.faceCrop([0, 0, 0.1, 0.1]).offsetX, accuracy: 1e-9)
    }

    func testPeopleAndFacesInTheDashboardsWords() {
        XCTAssertEqual("12 faces · 3 to check", PhotosRules.personLine(FacePerson(id: 1, name: "Sam", faces: 12, confirmed: 9)))
        XCTAssertEqual("4 faces", PhotosRules.personLine(FacePerson(id: 1, name: "Sam", faces: 4, confirmed: 4)))
        XCTAssertEqual("1 face", PhotosRules.personLine(FacePerson(id: 1, name: "Sam", faces: 1, confirmed: 1)))
        XCTAssertEqual("1,200 faces", PhotosRules.faces(1200))
        XCTAssertEqual("Sam (suggested)", PhotosRules.detailsFaceLabel(DetailsFace(personID: 1, name: "Sam")))
        XCTAssertEqual("Sam", PhotosRules.detailsFaceLabel(DetailsFace(personID: 1, name: "Sam", confirmed: true)))
        XCTAssertEqual("someone not named yet", PhotosRules.detailsFaceLabel(DetailsFace(groupID: 4)))
        XCTAssertEqual("a hidden group", PhotosRules.detailsFaceLabel(DetailsFace(groupID: 4, hidden: true)))
        XCTAssertEqual("party.mp4 · 1:05–1:20",
                       PhotosRules.faceLabel(FaceRow(faceID: 1, relPath: "2024/party.mp4", kind: "video", atS: 65, endS: 80)))
        XCTAssertEqual("a.jpg", PhotosRules.faceLabel(FaceRow(faceID: 1, relPath: "a.jpg")))
    }

    func testNamingPicksSomeoneTheHouseKnowsElseANewName() throws {
        let people = [HouseholdPerson(id: 3, name: "Sam"), HouseholdPerson(id: 4, name: "Alex")]
        func json(_ d: Data?) throws -> [String: Any] {
            try XCTUnwrap(JSONSerialization.jsonObject(with: try XCTUnwrap(d)) as? [String: Any])
        }
        XCTAssertEqual(3, try json(PhotosRules.nameBody("  sam ", people: people))["person_id"] as? Int)
        XCTAssertEqual("Robin", try json(PhotosRules.nameBody("Robin", people: people))["name"] as? String)
        XCTAssertNil(PhotosRules.nameBody("  ", people: people))
    }

    func testForgetIsAnAdminsOrThePersonsOwnPhones() {
        XCTAssertTrue(PhotosRules.offersForget(admin: true, ownerPersonID: nil, personID: 3, shared: false))
        XCTAssertTrue(PhotosRules.offersForget(admin: false, ownerPersonID: 3, personID: 3, shared: false))
        XCTAssertFalse(PhotosRules.offersForget(admin: false, ownerPersonID: 4, personID: 3, shared: false))
        XCTAssertFalse(PhotosRules.offersForget(admin: true, ownerPersonID: 3, personID: 3, shared: true))
        XCTAssertEqual("Forget my face?", PhotosRules.forgetTitle(mine: true, name: "Sam"))
        XCTAssertEqual("Forget Sam’s face?", PhotosRules.forgetTitle(mine: false, name: "Sam"))
        XCTAssertTrue(PhotosRules.forgetBody("Sam").hasSuffix("This can’t be undone."))
    }

    func testPeopleIsATabOnlyWithFacesOnAndNeverOnASharedScreen() {
        XCTAssertEqual(["timeline", "favorites", "albums", "folders", "people"], PhotosRules.tabs(facesOn: true, shared: false))
        XCTAssertEqual(["timeline", "favorites", "albums", "folders"], PhotosRules.tabs(facesOn: false, shared: false))
        XCTAssertEqual(["timeline", "albums", "folders"], PhotosRules.tabs(facesOn: true, shared: true))
    }

    func testDeleteIsTheFilesRule() {
        let signedIn = AdminSession.State.signedIn(server: "http://192.168.1.20:6369", idleUntilMs: nil, keptUntilMs: nil)
        XCTAssertNil(PhotosRules.deleteLine(signedIn, sharedScreen: false), "admin held: the delete itself")
        XCTAssertEqual(PhotosRules.deleteShared, PhotosRules.deleteLine(signedIn, sharedScreen: true))
        XCTAssertEqual(AdminDeleteWords.filesOrPhone, PhotosRules.deleteLine(.signedOut, sharedScreen: false))
        XCTAssertFalse(deletesAdminHeld(signedIn, sharedScreen: true), "never on a shared screen")
    }

    func testFoldersAreTheFoldersInPictures() {
        XCTAssertEqual("Pictures", PhotosRules.folderTitle(""))
        XCTAssertEqual("2024", PhotosRules.folderTitle("Trips/2024"))
        XCTAssertNil(PhotosRules.folderUp(""))
        XCTAssertEqual("", PhotosRules.folderUp("Trips"))
        XCTAssertEqual("Trips", PhotosRules.folderUp("Trips/2024"))
        XCTAssertTrue(FolderEntry(name: "x", isDir: true).inFolder)
        XCTAssertTrue(FolderEntry(name: "x.jpg", kind: "image").inFolder)
        XCTAssertFalse(FolderEntry(name: "x.mp4", kind: "video").inFolder, "photos only: a clip is on Videos")
        XCTAssertFalse(FolderEntry(name: "x.pdf", kind: "pdf").inFolder)
        let item = FolderEntry(name: "a.jpg", rel: "Trips/a.jpg", kind: "image").item(libraryID: PhotosConfig.picturesLibrary)
        XCTAssertNil(item.id)
        XCTAssertEqual("/api/media/items/details?library_id=core%3Apictures&path=Trips%2Fa.jpg", PhotosRules.detailsPath(item))
    }

    func testAPersonsItemOpensAtTheirFirstAppearance() {
        let it = PersonItem(itemID: 5, libraryID: "core:videos", relPath: "x/party.mp4", kind: "video", moments: [12, 30]).item
        XCTAssertEqual("party.mp4", it.name)
        XCTAssertEqual(12, it.atS)
        XCTAssertEqual(5, it.id)
    }

    func testTheDetailsAreReadLeniently() throws {
        let d = try JSONDecoder().decode(MediaDetails.self, from: Data(#"""
        {"id":9,"kind":"video","name":"party.mp4","folder":"2024","library":"Videos","size_bytes":2048,
         "duration_s":80,"taken_at":"2024-07-04T12:00:00+00:00","date_from":"photo","missing":false,
         "understanding":{"on":true,"faces_shown":true,"places_shown":false},
         "analysis":{"state":"done","vision_model":"qwen2.5vl:7b"},
         "might_show":"a party","tags":["cake"],"text":null,"faces":[{"person_id":3,"name":"Sam","confirmed":true,"at_s":12}],
         "frames":[{"at_s":4,"might_show":"a cake"}],"frames_page":{"offset":0,"limit":100,"total":120,"more":true,"next":100},
         "transcript":[{"start_s":1,"end_s":2,"text":"happy birthday"}],"summary":{"text":"A party.","suggested_title":"Birthday"}}
        """#.utf8))
        XCTAssertTrue(d.understandingOn)
        XCTAssertTrue(d.facesShown)
        XCTAssertFalse(d.placesShown)
        XCTAssertEqual("done", d.state)
        XCTAssertEqual("qwen2.5vl:7b", d.visionModel)
        XCTAssertEqual(1, d.faces?.count)
        XCTAssertEqual(100, d.framesPage?.next)
        XCTAssertEqual("happy birthday", d.transcript.first?.text)
        XCTAssertEqual("Birthday", d.suggestedTitle)
        // A server that left the blocks out: nothing fails.
        let bare = try JSONDecoder().decode(MediaDetails.self, from: Data(#"{"id":1}"#.utf8))
        XCTAssertFalse(bare.understandingOn)
        XCTAssertNil(bare.faces)
    }

    // MARK: - the thumbnail store

    @MainActor
    func testAThumbnailNotMadeYetIsAskedForAgainWhenThePushNamesIt() async {
        let calls = Shared<[String]>([])
        let answers = Shared<[String: Data]>([:])
        let store = PhotoThumbStore(fetch: { path in
            calls.mutate { $0.append(path) }
            return answers.current[path] ?? Data()
        })
        let path = PhotosRules.thumbPath(libraryID: "core:pictures", path: "a.jpg", video: false)
        let ident = PhotosRules.thumbIdent(libraryID: "core:pictures", path: "a.jpg", video: false)
        store.want(path, ident: ident)
        await settle { store.thumb(path) == .waiting }
        XCTAssertEqual(.waiting, store.thumb(path), "a 204: waiting, not failed")
        store.want(path, ident: ident)
        XCTAssertEqual(1, calls.current.count, "a waiting one is not asked for again by a redraw")
        // Another picture's push: nothing.
        store.ready([PhotosRules.thumbIdent(libraryID: "core:pictures", path: "b.jpg", video: false)])
        XCTAssertEqual(1, calls.current.count)
        answers.set([path: Data(repeating: 7, count: 500)])
        store.received(StateEvent(
            type: PhotosConfig.thumbsReady,
            frame: #"{"type":"media_thumbs.ready","data":{"items":[{"kind":"thumb","library_id":"core:pictures","path":"a.jpg","size":"m"}]}}"#
        ))
        await settle { if case .image = store.thumb(path) { return true }; return false }
        XCTAssertEqual(2, calls.current.count)
        XCTAssertEqual(500, store.heldBytes)
    }

    @MainActor
    func testTheStoreHoldsNoMoreThanItsLimits() async {
        let store = PhotoThumbStore(fetch: { _ in Data(repeating: 1, count: 1000) })
        for i in 0..<(PhotoThumbStore.capacity + 50) {
            store.want("/t\(i)", ident: "t\(i)")
        }
        await settle { store.count <= PhotoThumbStore.capacity && store.heldBytes == store.count * 1000 }
        XCTAssertLessThanOrEqual(store.count, PhotoThumbStore.capacity)
        XCTAssertLessThanOrEqual(store.heldBytes, PhotoThumbStore.byteBudget)
        store.serverChanged()
        XCTAssertEqual(0, store.count)
        XCTAssertEqual(0, store.heldBytes)
    }

    @MainActor
    private func settle(_ done: @MainActor () -> Bool, file: StaticString = #filePath, line: UInt = #line) async {
        for _ in 0..<settleYieldLimit {
            if done() { return }
            await Task.yield()
        }
        XCTFail("never settled", file: file, line: line)
    }
}
