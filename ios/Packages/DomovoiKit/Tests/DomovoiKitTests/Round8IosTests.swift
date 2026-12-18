import XCTest
@testable import DomovoiKit

/// Security round 8, the iPhone's calls, friend files and playlists:
/// R8-IOS-FRIENDS-1 (a friend's picture is never decoded in the app),
/// R8-IOS-FRIENDS-2 (the Later sentence is true) and R8-IOS-REST-2 (a
/// playlist write that lands after a move of house changes nothing).
@MainActor
final class Round8IosTests: XCTestCase {

    private let server = "http://10.0.0.42:6369"
    private let elsewhere = "http://10.0.0.99:6369"

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    // MARK: - R8-IOS-FRIENDS-1

    func testTheLimitIs50MBAndTheListingDecidesBeforeAnyFetch() {
        XCTAssertEqual(FriendPicturePreview.maxBytes, 50 * 1024 * 1024)
        XCTAssertEqual(FriendPicturePreview.verdict(size: 1_000), .fetch)
        XCTAssertEqual(FriendPicturePreview.verdict(size: FriendPicturePreview.maxBytes), .fetch)
        XCTAssertEqual(FriendPicturePreview.verdict(size: FriendPicturePreview.maxBytes + 1), .tooBig)
        XCTAssertEqual(FriendPicturePreview.verdict(size: 0), .fetch)
        XCTAssertEqual(FriendPicturePreview.verdict(size: nil), .tooBig, "no size listed: Save only")
        XCTAssertEqual(FriendPicturePreview.verdict(size: -1), .tooBig, "a negative size: Save only")
    }

    private func friendPicture(size: Int64?) -> FileEntry {
        FileEntry(name: "beach.jpg", rel: "From Smiths/beach.jpg", size: size, kind: "image", fromFriend: "Smiths")
    }

    private func previewModel(
        _ entry: FileEntry,
        fetch: @Sendable @escaping (String, URL, Int64) async throws -> URL,
        active: @MainActor @escaping () -> String = { "http://10.0.0.42:6369" }
    ) -> FriendPicturePreviewModel {
        FriendPicturePreviewModel(entry: entry, server: active, fetch: fetch, slot: "r8test\(UUID().uuidString.prefix(6))")
    }

    private func settle(_ done: @MainActor () -> Bool, _ what: String) async {
        for _ in 0..<2000 {
            if done() { return }
            await Task.yield()
            try? await Task.sleep(for: .milliseconds(1))
        }
        XCTFail("never settled: \(what)")
    }

    /// Over the limit by the listing: nothing is fetched at all, and the
    /// state says Save is the way.
    func testAPictureOverTheLimitIsNeverFetchedForPreview() async {
        let asked = Shared(0)
        let model = previewModel(friendPicture(size: FriendPicturePreview.maxBytes + 1)) { _, into, _ in
            asked.set(asked.current + 1)
            return into
        }
        model.start(from: "core:documents")
        XCTAssertEqual(model.state, .tooBig)
        for _ in 0..<50 { await Task.yield() }
        XCTAssertEqual(asked.current, 0, "a fetch was made for a picture the listing said was too big")
    }

    /// A fetch gets the capped path and the limit, and hands the previewer a
    /// file URL, which goes when the person is done.
    func testAPictureUnderTheLimitComesDownCappedToAFileForThePreviewer() async throws {
        let seen = Shared<(String, Int64)?>(nil)
        let model = previewModel(friendPicture(size: 2_000)) { path, into, cap in
            seen.set((path, cap))
            try Data("pixels".utf8).write(to: into, options: .atomic)
            return into
        }
        model.start(from: "core:documents")
        await settle({ if case .ready = model.state { return true } else { return false } }, "ready")
        guard case .ready(let url) = model.state else { return XCTFail("not ready") }
        XCTAssertEqual(seen.current?.1, FriendPicturePreview.maxBytes, "the byte cap rode along")
        XCTAssertTrue(seen.current?.0.hasPrefix("/api/files/download?") == true)
        XCTAssertTrue(url.isFileURL)
        XCTAssertTrue(FileManager.default.fileExists(atPath: url.path))
        model.finish()
        XCTAssertFalse(FileManager.default.fileExists(atPath: url.path), "the temporary file stayed")
        XCTAssertEqual(model.state, .idle)
    }

    /// No size, a negative one or a non-numeric one in the listing: nothing is
    /// fetched for a preview and Save is the way.
    func testAMissingNegativeOrNonNumericSizeIsNeverFetchedForPreview() async throws {
        let json = #"[{"name":"a.jpg","rel":"a.jpg","kind":"image","from_friend":"Smiths"},"#
            + #"{"name":"b.jpg","rel":"b.jpg","kind":"image","from_friend":"Smiths","size":-5},"#
            + #"{"name":"c.jpg","rel":"c.jpg","kind":"image","from_friend":"Smiths","size":"big"},"#
            + #"{"name":"d.jpg","rel":"d.jpg","kind":"image","from_friend":"Smiths","size":12.5}]"#
        let entries = try JSONDecoder().decode([FileEntry].self, from: Data(json.utf8))
        XCTAssertEqual(entries.count, 4, "a bad size does not drop the row")
        for entry in entries {
            let asked = Shared(0)
            let model = previewModel(entry) { _, into, _ in
                asked.set(asked.current + 1)
                return into
            }
            model.start(from: "core:documents")
            XCTAssertEqual(model.state, .tooBig, entry.name)
            await Task.yield()
            XCTAssertEqual(asked.current, 0, "\(entry.name): nothing fetched")
        }
    }

    /// IOS-FIXES-10a: no listed size is not "too big": its own wording; a
    /// size over the ceiling keeps "too big".
    func testTheSaveOnlyLineSaysTooBigOnlyForASizeThatIsOverTheLimit() {
        XCTAssertEqual(FriendPictureStrings.saveOnlyLine(size: FriendPicturePreview.maxBytes + 1), FriendPictureStrings.tooBig)
        for size in [nil, -1] as [Int64?] {
            XCTAssertEqual(FriendPictureStrings.saveOnlyLine(size: size), FriendPictureStrings.sizeUnknown)
        }
        XCTAssertEqual(FriendPictureStrings.sizeUnknown,
                       "This picture\u{2019}s size isn\u{2019}t known, so it isn\u{2019}t opened here. You can save it.")
        XCTAssertFalse(FriendPictureStrings.sizeUnknown.contains("too big"))
        XCTAssertTrue(FriendPictureStrings.tooBig.contains("too big"))
    }

    /// IOS-FIXES-10b: the ring-when-away note says the link goes over Tor.
    func testTheRingWhenAwayNoteSaysTheLinkGoesOverTor() {
        XCTAssertTrue(AwayCallStrings.ringWhenAwayNote.contains("over Tor"))
    }

    /// The listing was believed and then lied: the stream's own ceiling says
    /// so, and the answer is Save, not a failure.
    func testAListingThatLiedEndsAtTheStreamingCeiling() async {
        let model = previewModel(friendPicture(size: 1_000)) { _, _, _ in
            throw DomovoiError.notPermitted(TransferStrings.overTheCap)
        }
        model.start(from: "core:documents")
        await settle({ model.state == .tooBig }, "too big by the bytes")
    }

    /// An answer that lands after the phone moved house is dropped, and its
    /// file removed.
    func testAFileThatLandsAfterMovingHouseIsDropped() async throws {
        let house = Shared("http://10.0.0.42:6369")
        let gate = Shared(false)
        let landed = Shared<URL?>(nil)
        let model = previewModel(friendPicture(size: 100), fetch: { _, into, _ in
            for _ in 0..<2000 where !gate.current { try await Task.sleep(for: .milliseconds(1)) }
            try Data("old house".utf8).write(to: into, options: .atomic)
            landed.set(into)
            return into
        }, active: { house.current })
        model.start(from: "core:documents")
        house.set("http://10.0.0.99:6369")
        gate.set(true)
        await settle({ landed.current != nil }, "the fetch")
        for _ in 0..<200 { await Task.yield() }
        XCTAssertEqual(model.state, .loading, "the old house's picture was handed to the previewer")
        if let url = landed.current {
            XCTAssertFalse(FileManager.default.fileExists(atPath: url.path), "its file was kept")
        }
        model.finish()
    }

    /// A friend's picture takes the previewer's route, never the app's
    /// in-process viewer, and a household picture is unchanged.
    func testOnlyAReceivedFileIsPreviewedThisWay() {
        XCTAssertTrue(friendPicture(size: 1).isReceived)
        XCTAssertFalse(FileEntry(name: "a.jpg", rel: "a.jpg", kind: "image").isReceived)
    }

    // MARK: - R8-IOS-FRIENDS-2

    func testLaterSaysWhatLaterReallyDoes() {
        let line = FhShareWords.laterSaid
        XCTAssertFalse(line.contains("until someone answers"), "the old, untrue sentence")
        XCTAssertTrue(line.contains("14 days"), "an unanswered offer expires after 14 days (shares.expire)")
    }

    // MARK: - R8-IOS-REST-2

    private final class Park: Sendable {
        let arrived = Shared(false)
        let release = Shared(false)
        let methods = Shared<[String]>([])
        let paths = Shared<[String]>([])

        func install() {
            StubURLProtocol.dispatch { [self] request in
                guard let parts = request.url.flatMap({ URLComponents(url: $0, resolvingAgainstBaseURL: false) })
                else { return .json("{}", status: 404) }
                if parts.path == "/api/health" {
                    let challenge = (parts.queryItems ?? []).first { $0.name == "challenge" }?.value
                    return .json((try? TestIdentity.real.healthBody(challenge: challenge)) ?? "{}")
                }
                let method = request.httpMethod ?? "GET"
                if parts.path.hasPrefix("/api/playlists"), method != "GET" {
                    methods.mutate { $0.append(method) }
                    paths.mutate { $0.append(parts.path) }
                    arrived.set(true)
                    for _ in 0..<400 where !release.current { Thread.sleep(forTimeInterval: 0.002) }
                    if method == "POST", parts.path == "/api/playlists" {
                        return .json(#"{"id":21,"name":"new one","track_count":0}"#, status: 201)
                    }
                    return .json("", status: 204)
                }
                return .json("[]")
            }
        }
    }

    private func rig() -> (AppContainer, InMemoryShellStore) {
        let store = InMemoryShellStore(serverURL: server, token: "household-abc")
        store.trustServer(server, identity: TestIdentity.real.pin)
        let container = AppContainer(
            store: store,
            vault: TokenVault(items: InMemoryKeychain()),
            lock: HouseholdLock(),
            clock: { 0 },
            configuration: StubURLProtocol.session(timeout: 1)
        )
        return (container, store)
    }

    private func moveHouse(_ store: InMemoryShellStore) {
        store.trustServer(elsewhere, identity: TestIdentity.real.pin)
        XCTAssertTrue(store.setServerURL(elsewhere))
    }

    /// The sheet's "create and add": the 201's id belongs to the house that
    /// made it. After a move of house the add is never sent to the new house
    /// and the sheet says nothing about the old one.
    func testACreateInTheAddSheetThatLandsAfterMovingHouseSendsAndSaysNothing() async {
        let park = Park()
        park.install()
        let (container, store) = rig()
        let model = MusicAddToPlaylistModel(track: LibraryTrack(id: 12, title: "Alpha"), container: container)
        model.newName = "new one"
        XCTAssertTrue(model.create())
        await settle({ park.arrived.current }, "the create reaches the house")

        moveHouse(store)
        park.release.set(true)
        for _ in 0..<400 {
            await Task.yield()
            try? await Task.sleep(for: .milliseconds(1))
        }
        XCTAssertEqual(park.methods.current, ["POST"], "the add went to the other house (or any second write left)")
        XCTAssertNil(model.toast, "the old house's `created` was said on the new house's sheet")
        XCTAssertFalse(model.mutated)
        XCTAssertEqual(model.newName, "new one", "the typing was cleared for the wrong house")
    }

    /// The Playlists tab's form: the new playlist of the house left is not
    /// opened, toasted or refreshed against the new one.
    func testTheTabsCreateThatLandsAfterMovingHouseReturnsNothing() async {
        let park = Park()
        park.install()
        let (container, store) = rig()
        let model = MusicPlaylistsModel(container: container, deviceID: "ios-ab12cd34ef567890")
        model.newPlaylist.toggle()
        model.newPlaylist.name = "new one"
        let result = Task { @MainActor in await model.createPlaylist() }
        await settle({ park.arrived.current }, "the create reaches the house")
        moveHouse(store)
        park.release.set(true)
        let made = await result.value
        XCTAssertNil(made, "the first house's playlist 21 was handed to the second house's tab")
        XCTAssertNil(model.takeToast())
        XCTAssertNil(model.newPlaylist.error)
    }

    /// A toggle (and the detail sheet's writes) behave the same.
    func testAToggleThatLandsAfterMovingHouseSaysNothing() async {
        let park = Park()
        park.install()
        let (container, store) = rig()
        let model = MusicAddToPlaylistModel(track: LibraryTrack(id: 12, title: "Alpha"), container: container)
        XCTAssertTrue(model.toggle(Playlist(id: 4, name: "road trip")))
        await settle({ park.arrived.current }, "the add reaches the house")
        moveHouse(store)
        park.release.set(true)
        for _ in 0..<400 {
            await Task.yield()
            try? await Task.sleep(for: .milliseconds(1))
        }
        XCTAssertNil(model.toast)
        XCTAssertFalse(model.mutated)
    }

    func testTheDetailSheetsRemoveThatLandsAfterMovingHouseSaysNothing() async {
        let park = Park()
        park.install()
        let (container, store) = rig()
        let model = MusicPlaylistDetailModel(
            playlist: Playlist(id: 4, name: "road trip"), container: container, deviceID: "ios-ab12cd34ef567890"
        )
        XCTAssertTrue(model.remove(LibraryTrack(id: 12, title: "Alpha")))
        await settle({ park.arrived.current }, "the remove reaches the house")
        moveHouse(store)
        park.release.set(true)
        for _ in 0..<400 {
            await Task.yield()
            try? await Task.sleep(for: .milliseconds(1))
        }
        XCTAssertNil(model.toast, "said on the wrong house's sheet")
    }
}
