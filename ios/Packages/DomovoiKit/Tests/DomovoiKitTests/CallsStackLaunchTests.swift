import Foundation
import XCTest
@testable import DomovoiKit

/// Calls at app launch: the stack the app builds (``CallsStack``, which the
/// app's `CallsAppWiring` calls with CallKit and AVAudioSession), built here
/// with fakes, the way launch builds it. A crash in that wiring (a forward
/// reference, a closure that reads what isn't there yet, a sink that fires
/// before the models exist) shows up here on the Mac, where the app's own
/// target is only compiled in CI and never run.
@MainActor
final class CallsStackLaunchTests: XCTestCase {

    private let server = "http://10.0.0.42:6369"

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    /// One ringer for both kinds of call, as CallKit's is.
    @MainActor
    private final class StackRinger: CallsStackRinger {
        weak var model: CallsModel?
        weak var away: AwayCallsModel?
        var rung: [CallsRing] = []
        var stopped: [CallsRingStop] = []
        var missedCalls: [CallsRing] = []
        func ring(_ ring: CallsRing, id: UUID) async -> Bool { rung.append(ring); return true }
        func ringStopped(id: UUID, reason: CallsRingStop) { stopped.append(reason) }
        func outgoing(id: UUID, label: String) {}
        func callConnected(id: UUID) {}
        func callEnded(id: UUID) {}
        func missed(_ ring: CallsRing) { missedCalls.append(ring) }
    }

    private func makeContainer() -> AppContainer {
        AppContainer(
            store: InMemoryShellStore(serverURL: server, token: "household-abc"),
            vault: TokenVault(items: InMemoryKeychain()),
            lock: HouseholdLock(),
            clock: { 0 },
            configuration: StubURLProtocol.session(timeout: 1)
        )
    }

    private func makeStack(
        _ container: AppContainer,
        ringer: StackRinger,
        memory: InMemoryAwayCallMemory = InMemoryAwayCallMemory(),
        vault: CallsRingKeyVault = CallsRingKeyVault(items: InMemoryKeychain()),
        busyElsewhere: @MainActor @escaping () -> Bool = { false }
    ) -> CallsStack {
        CallsStack(
            container: container,
            ringer: ringer,
            vault: vault,
            transport: URLSessionDropInTransport(),
            memory: memory,
            audio: { RecordingDropInAudio() },
            session: { RecordingPlayerAudioSession() },
            permission: { FixedMicPermission(true) },
            speaker: { _ in },
            busyElsewhere: busyElsewhere
        )
    }

    /// Built the way launch builds it, then everything launch (and the next
    /// minutes of the app) does to it: a server change, a network change, the
    /// app's word on away and on screen, the away link coming and going.
    /// Nothing traps, both models are idle, and the stack goes away.
    func testTheStackBuildsAndTakesTheLaunchEventsAndIsReleased() async {
        weak var weakStack: CallsStack?
        weak var weakModel: CallsModel?
        weak var weakAway: AwayCallsModel?
        weak var weakRinger: StackRinger?
        weak var weakContainer: AppContainer?
        do {
            let container = makeContainer()
            weakContainer = container
            let ringer = StackRinger()
            weakRinger = ringer
            let memory = InMemoryAwayCallMemory()
            memory.setRooms([AwayCallRoom(roomID: "kitchen", label: "Kitchen")], for: server)
            let sinksBefore = container.serverChangeSinkCount
            // A registered ring key, so the home line is "connecting" and a
            // network change has something to do.
            let vault = CallsRingKeyVault(items: InMemoryKeychain())
            vault.set(CallsRingKey(seed: AwayKeyCodec.unbase64url(CallsProofTests.seed, size: 32)!,
                                   deviceID: "ios-7f3a", fingerprint: "SHA256:test-house-fingerprint"), for: server)
            let stack = makeStack(container, ringer: ringer, memory: memory, vault: vault)
            weakStack = stack
            weakModel = stack.model
            weakAway = stack.away

            // The stack handed its models to the ringer, as CallKit's
            // answer and decline reach them through it.
            XCTAssertTrue(ringer.model === stack.model)
            XCTAssertTrue(ringer.away === stack.away)
            XCTAssertNil(stack.model.call)
            XCTAssertNil(stack.away.call)
            XCTAssertEqual(stack.away.rooms.map(\.roomID), ["kitchen"], "the rooms remembered for the server are read at once")

            // The sinks are the container's real ones. The network change
            // first, alone: the home line was waiting ("connecting"), and a
            // network change makes it try again, which, with no house
            // proving itself, ends "not proven". Only the network sink does
            // that here, so it is proven wired before the server sink fires.
            XCTAssertEqual(stack.model.line, .notNow(CallsStrings.connecting))
            container.network.seen(.path, "default") { facts in
                var next = facts
                next.status = "satisfied"
                next.addresses = ["192.168.1.5/24"]
                return next
            }
            container.network.seen(.path, "default") { facts in
                var next = facts
                next.addresses = ["192.168.1.6/24"]
                return next
            }
            XCTAssertEqual(container.network.changeCount, 1)
            await settleOnWall({ stack.model.line == .notNow(CallsStrings.notProven) }, "the network change reached the home model")
            XCTAssertEqual(stack.away.rooms.map(\.roomID), ["kitchen"], "the server sink has not fired")

            // Then the server change: the away model forgets what the old
            // house said and reads its memory again.
            memory.setRooms([AwayCallRoom(roomID: "den", label: "Den")], for: server)
            container.serverAddressChanged()
            await settleOnWall({ stack.away.rooms.map(\.roomID) == ["den"] }, "the server change reached the away model")

            // The app's word and the away link.
            let link = ScriptedCallSignalling()
            link.replies["call.listen"] = .open(["calls": 1, "audio": true, "ring_timeout_sec": 30])
            memory.setCalls(1, for: server)
            stack.away.update(away: true, active: true)
            stack.away.linkChanged(link)
            stack.away.update(away: true, active: false)
            stack.away.update(away: false, active: true)
            stack.away.roomModeChanged()
            stack.away.linkChanged(nil)
            XCTAssertFalse(stack.away.canCall)
            XCTAssertNil(stack.away.call)
            stack.model.appBecameActive()
            stack.model.roomModeChanged(active: false)
            stack.model.appStoppedRunning()
            XCTAssertNil(stack.model.call)

            // The stack stops listening to the container, and the models go
            // with it. (The away model's server closure holds the
            // container, and the container held the sinks; stopping breaks
            // that loop. The app never stops its stack.)
            XCTAssertEqual(container.serverChangeSinkCount, sinksBefore + 1)
            stack.stop()
            XCTAssertEqual(container.serverChangeSinkCount, sinksBefore)
        }
        await settleOnWall({
            weakStack == nil && weakModel == nil && weakAway == nil && weakRinger == nil && weakContainer == nil
        }, "the stack, its models, the ringer and the container were freed")
    }

    /// Both models are given the same "busy elsewhere" answer, and it is read
    /// only when a ring arrives, never while the stack is built.
    func testBusyElsewhereIsNotReadWhileTheStackIsBuilt() {
        var asked = 0
        let container = makeContainer()
        let ringer = StackRinger()
        let stack = makeStack(container, ringer: ringer, busyElsewhere: { asked += 1; return false })
        XCTAssertEqual(asked, 0)
        stack.stop()
    }
}
