import Foundation
import XCTest
@testable import DomovoiKit

/// Listening along against a running house, through this app's own
/// ``ListenAlongModel`` and ``DomovoiClient`` over real sockets.
///
/// **Skipped unless `DOMOVOI_LISTEN_E2E_WEB` names the dashboard and
/// `DOMOVOI_LISTEN_E2E_CORE` the core** of a throwaway house whose room
/// `kitchen` plays. The maintainers' harness for it (a house with the real
/// listen routes, registry and dashboard proxy, and a stubbed player whose
/// state a `/stub/…` hook sets) lives outside this repository.
@MainActor
final class ListenAlongE2ETests: XCTestCase {

    private var web: String { ProcessInfo.processInfo.environment["DOMOVOI_LISTEN_E2E_WEB"] ?? "" }
    private var core: String { ProcessInfo.processInfo.environment["DOMOVOI_LISTEN_E2E_CORE"] ?? "" }
    private let device = "ios-e2e-0011223344"

    override func setUpWithError() throws {
        try XCTSkipIf(web.isEmpty || core.isEmpty, "no house to listen along with")
    }

    private func model() -> (ListenAlongModel, RecordingListenAlongAudio) {
        let store = InMemoryShellStore(serverURL: web)
        let container = AppContainer(
            store: store,
            vault: TokenVault(items: InMemoryKeychain()),
            lock: HouseholdLock(),
            configuration: DomovoiClient.defaultConfiguration()
        )
        let audio = RecordingListenAlongAudio()
        let made = ListenAlongModel(
            client: container.client,
            deviceID: device,
            audio: audio,
            session: RecordingPlayerAudioSession(),
            lockScreen: RecordingNowPlayingPublisher(),
            wait: { _ in try await Task.sleep(for: .seconds(3600)) },
            pollWait: { _ in try await Task.sleep(for: .seconds(3600)) }
        )
        addTeardownBlock { @MainActor in if made.isActive { await made.leaveNow() } }
        return (made, audio)
    }

    private func hook(_ path: String) async throws {
        var request = URLRequest(url: URL(string: core + path)!)
        request.httpMethod = "POST"
        let (_, response) = try await URLSession.shared.data(for: request)
        XCTAssertEqual(200, (response as? HTTPURLResponse)?.statusCode, path)
    }

    private func say(_ line: String) { print("LISTEN-E2E \(line)") }

    /// Whether the house lists this phone as listening now.
    private func houseListsMe() async throws -> Bool {
        let (data, _) = try await URLSession.shared.data(from: URL(string: core + "/stub/listeners")!)
        return String(decoding: data, as: UTF8.self).contains(device)
    }

    func testJoinHeartbeatLeaveAndTheStopPaths() async throws {
        try await hook("/stub/state/kitchen/play")
        let (m, audio) = model()

        // join → heartbeat → leave
        let joined = await m.joinNow("kitchen")
        XCTAssertTrue(joined, m.toast ?? "")
        XCTAssertEqual(.listening, m.phase)
        XCTAssertEqual("kitchen", m.hostRoom)
        XCTAssertEqual(1, audio.started.count)
        say("join: listening host=\(m.hostRoom ?? "-") stream=\(m.streamURL ?? "-") state=\(m.state ?? "-") listeners=\(m.listeners.map(\.name))")
        await m.beat()
        XCTAssertEqual(.listening, m.phase)
        say("heartbeat: still listening state=\(m.state ?? "-")")
        try await hook("/stub/state/kitchen/pause")
        await m.beat()
        XCTAssertTrue(m.isPaused)
        say("heartbeat after pause: state=\(m.state ?? "-") (stream kept: \(audio.started.count) start)")
        try await hook("/stub/state/kitchen/play")
        let trouble = await m.leaveNow()
        XCTAssertNil(trouble)
        XCTAssertEqual(.idle, m.phase)
        say("leave: idle, audio stops=\(audio.stops)")
        // A second leave: the house says not_listening (404), by code.
        let again = await m.leaveNow()
        XCTAssertEqual(ListenAlongCode.notListening, again?.houseCode)
        say("leave again: \(again?.failure?.status ?? 0) code=\(again?.houseCode ?? "-") said=\(again?.houseSentence ?? "-")")

        // not_listening (the house forgot the phone) → one silent re-join
        await m.joinNow("kitchen")
        try await hook("/stub/forget/\(device)")
        let forgotten = try await houseListsMe()
        XCTAssertFalse(forgotten, "the house forgot the phone")
        await m.beat()
        XCTAssertEqual(.listening, m.phase, "re-joined silently")
        let back = try await houseListsMe()
        XCTAssertTrue(back, "the house lists the phone again: it re-joined")
        XCTAssertNil(m.takeToast())
        say("not_listening: forgotten=\(!forgotten) then re-joined silently, listed again=\(back), phase=\(m.phase)")

        // stopped (a person said stop in the room)
        try await hook("/stub/person-stop/kitchen")
        await m.beat()
        XCTAssertEqual(.idle, m.phase)
        let stopped = m.takeToast()
        XCTAssertEqual("The music in Kitchen stopped.", stopped)
        say("stopped: \(stopped ?? "-")")

        // a join on a stopped room: 409 nothing_playing, the house's sentence
        let refused = await m.joinNow("kitchen")
        XCTAssertFalse(refused)
        let nothing = m.takeToast()
        XCTAssertEqual("Nothing is playing in Kitchen.", nothing)
        say("join while stopped: \(nothing ?? "-")")

        // not_listening while the room stopped: the re-join is refused, said
        try await hook("/stub/state/kitchen/play")
        await m.joinNow("kitchen")
        try await hook("/stub/forget/\(device)")
        try await hook("/stub/state/kitchen/stop")
        await m.beat()
        XCTAssertEqual(.idle, m.phase)
        let gone = m.takeToast()
        say("not_listening + room stopped: \(gone ?? "-")")
        XCTAssertEqual("Nothing is playing in Kitchen.", gone)

        // an unknown room: 404 no_such_room, the house's sentence
        await m.joinNow("attic")
        let attic = m.takeToast()
        XCTAssertEqual("That room isn't in this house.", attic)
        say("unknown room: \(attic ?? "-")")
    }
}
