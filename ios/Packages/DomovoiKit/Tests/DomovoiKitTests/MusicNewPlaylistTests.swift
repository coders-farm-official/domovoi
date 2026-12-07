import XCTest
@testable import DomovoiKit

/// "new playlist" on the Playlists tab (core-0218): the web's form, the same
/// create route as the add-to-playlist sheet, an empty playlist that the tab
/// opens, and every failure said in plain words.
@MainActor
final class MusicNewPlaylistTests: XCTestCase {

    private let server = "http://10.0.0.42:6369"
    private let phone = "ios-ab12cd34ef567890"

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    /// The house: `GET /api/playlists` an empty list, and `POST` as told.
    private func rig(create: @escaping @Sendable () -> StubURLProtocol.Answer) -> AppContainer {
        StubURLProtocol.dispatch { request in
            guard let url = request.url, let parts = URLComponents(url: url, resolvingAgainstBaseURL: false)
            else { return .json("{}", status: 404) }
            if parts.path == "/api/health" {
                let challenge = (parts.queryItems ?? []).first { $0.name == "challenge" }?.value
                return .json((try? TestIdentity.real.healthBody(challenge: challenge)) ?? "{}")
            }
            if parts.path == "/api/playlists" {
                return request.httpMethod == "POST" ? create() : .json("[]")
            }
            return .json("{}")
        }
        let store = InMemoryShellStore(serverURL: server, token: "household-abc")
        store.trustServer(server, identity: TestIdentity.real.pin)
        return AppContainer(
            store: store,
            vault: TokenVault(items: InMemoryKeychain()),
            lock: HouseholdLock(),
            clock: { 0 },
            configuration: StubURLProtocol.session(timeout: 1)
        )
    }

    private func posts() -> [URLRequest] {
        StubURLProtocol.recorded.filter { $0.httpMethod == "POST" && $0.url?.path == "/api/playlists" }
    }

    private func fields(_ request: URLRequest) throws -> [String: Any] {
        let data = try XCTUnwrap(request.httpBody)
        return try XCTUnwrap(try JSONSerialization.jsonObject(with: data) as? [String: Any])
    }

    func testTheBodyIsTheWebsFieldsWithEmptyOnesAsNull() throws {
        let full = try XCTUnwrap(try JSONSerialization.jsonObject(with: MusicNewPlaylistModel.body(
            name: "road trip", description: "  long drives ", emoji: " 🚗 "
        )) as? [String: Any])
        XCTAssertEqual("road trip", full["name"] as? String)
        XCTAssertEqual("long drives", full["description"] as? String)
        XCTAssertEqual("🚗", full["cover_emoji"] as? String)
        XCTAssertNil(full["cover_color"], "no color, as on Android")
        let bare = try XCTUnwrap(try JSONSerialization.jsonObject(with: MusicNewPlaylistModel.body(
            name: "x", description: " ", emoji: ""
        )) as? [String: Any])
        XCTAssertTrue(bare["description"] is NSNull)
        XCTAssertTrue(bare["cover_emoji"] is NSNull)
        let long = try XCTUnwrap(try JSONSerialization.jsonObject(with: MusicNewPlaylistModel.body(
            name: "n", description: String(repeating: "d", count: 600), emoji: "abcdef"
        )) as? [String: Any])
        XCTAssertEqual(MusicNewPlaylistModel.descriptionMax, (long["description"] as? String)?.count)
        XCTAssertEqual(4, (long["cover_emoji"] as? String)?.count)
    }

    func testCreateMakesAnEmptyPlaylistAndHandsItBackToOpen() async throws {
        let container = rig { .json(#"{"id":21,"name":"road trip","track_count":0}"#, status: 201) }
        let tab = MusicPlaylistsModel(container: container, deviceID: phone)
        let form = tab.newPlaylist
        XCTAssertFalse(form.open)
        form.toggle()
        XCTAssertTrue(form.open)
        XCTAssertFalse(form.mayCreate, "no name: no create")
        form.name = "  road trip "
        form.emoji = "🚗"
        XCTAssertTrue(form.mayCreate)
        let made = await tab.createPlaylist()
        XCTAssertEqual(21, made?.id)
        XCTAssertEqual(0, made?.trackCount, "an empty playlist")
        XCTAssertEqual(MusicMoreStrings.createdPlaylist("road trip"), tab.takeToast())
        XCTAssertFalse(form.open, "the form closes")
        XCTAssertEqual("", form.name)
        let request = try XCTUnwrap(posts().first)
        XCTAssertEqual("road trip", try fields(request)["name"] as? String)
        // The same route the add-to-playlist sheet creates with, and no add.
        XCTAssertEqual(MusicPlaylistPath.create, request.url?.path)
        XCTAssertTrue(StubURLProtocol.recorded.filter { $0.url?.path.hasSuffix("/tracks") == true }.isEmpty)
    }

    func testATakenNameIsSaidPlainlyAndTheTypingStays() async {
        let container = rig {
            .json(#"{"detail":"playlist named 'road trip' already exists (id=4)"}"#, status: 409)
        }
        let form = MusicNewPlaylistModel(container: container)
        form.toggle()
        form.name = "Road Trip"
        let made = await form.create()
        XCTAssertNil(made)
        XCTAssertEqual("There’s already a playlist called “Road Trip”. Pick another name.", form.error)
        XCTAssertTrue(form.open)
        XCTAssertEqual("Road Trip", form.name, "the typing stays")
    }

    func testNoAnswerIsSaidPlainlyNeverSilently() async {
        let container = rig { StubURLProtocol.Answer(error: URLError(.notConnectedToInternet)) }
        let form = MusicNewPlaylistModel(container: container)
        form.toggle()
        form.name = "road trip"
        let made = await form.create()
        XCTAssertNil(made)
        XCTAssertEqual("Creating the playlist failed (offline?)", form.error)
        XCTAssertTrue(form.open)
    }

    func testAnotherRefusalIsTheHousesOwnSentence() async {
        let container = rig {
            .json(#"{"detail":"cover_color must be a color value (hex, rgb(), oklch())"}"#, status: 400)
        }
        let form = MusicNewPlaylistModel(container: container)
        form.toggle()
        form.name = "road trip"
        _ = await form.create()
        XCTAssertEqual("cover_color must be a color value (hex, rgb(), oklch())", form.error)
    }

    func testAnEmptyNameSendsNothingAndSaysWhy() async {
        let container = rig { .json("{}", status: 500) }
        let form = MusicNewPlaylistModel(container: container)
        form.toggle()
        form.name = "   "
        let made = await form.create()
        XCTAssertNil(made)
        XCTAssertEqual(MusicMoreStrings.playlistNeedsName, form.error)
        XCTAssertTrue(posts().isEmpty)
    }

    func testCancelAndAnotherHouseForgetTheTyping() {
        let form = MusicNewPlaylistModel(container: rig { .json("{}") })
        form.toggle()
        form.name = "x"
        form.emoji = "🚗"
        form.toggle()
        XCTAssertFalse(form.open)
        XCTAssertEqual("", form.name)
        XCTAssertEqual("", form.emoji)
        form.toggle()
        form.name = "y"
        form.serverChanged()
        XCTAssertFalse(form.open)
        XCTAssertEqual("", form.name)
    }

    func testTheEmptyTabLeadsWithTheButtonAndKeepsTheHint() {
        XCTAssertEqual("new playlist", MusicMoreStrings.newPlaylist)
        XCTAssertEqual("0 playlists", MusicMoreStrings.playlistsCount(0))
        XCTAssertEqual("1 playlist", MusicMoreStrings.playlistsCount(1))
        XCTAssertEqual("3 playlists", MusicMoreStrings.playlistsCount(3))
        XCTAssertEqual("create one above, tap + on a library row, or say \"make a new playlist called X\"",
                       MusicMoreStrings.noPlaylistsNote)
    }
}
