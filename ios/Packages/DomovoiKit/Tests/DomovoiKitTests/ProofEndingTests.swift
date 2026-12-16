import Foundation
import XCTest
@testable import DomovoiKit

/// R8M-PHONES-2, second round: the document editor's gate is shut whenever the
/// identity gate would refuse the token, **whatever ended the proof**: its
/// epoch, the app leaving the foreground, or the proof's ten minutes.
@MainActor
final class EditorProofEndingTests: XCTestCase {

    @MainActor private final class Rig {
        var fresh = true
        var renewWorks = true
        var proofs = 0
        var renewals = 0
        var applied: [EditorEgressGate.Standing] = []
        let time = ManualTime()
        let identity = IdentityGate(
            probe: { _, _ in nil },
            pins: NoPins(),
            network: { "net" }
        )
        lazy var gate = EditorEgressGate(
            admits: { [unowned self] in self.fresh },
            prove: { [unowned self] in self.proofs += 1 },
            apply: { [unowned self] in self.applied.append($0) },
            renew: { [unowned self] in self.renewals += 1; return self.renewWorks && self.fresh },
            sleep: { [time = self.time] in try await time.sleep($0) }
        )

        /// Open it under a fresh proof, the way the page's first load does.
        func open() async {
            await gate.reprove()
            applied.removeAll()
            proofs = 0
            renewals = 0
        }
    }

    private struct NoPins: IdentityGate.PinStore {
        func pinFor(_ key: String) -> ServerIdentity.Pin? { nil }
        func pin(_ key: String, _ pin: ServerIdentity.Pin) {}
        func mayPinOnFirstProof(_ key: String) -> Bool { false }
    }

    // ---- the identity gate's epoch -------------------------------------------

    /// Red without the fix: the gate heard only the fingerprint and the
    /// server inputs, so a same-subnet network change left it open.
    func testTheIdentityGatesEpochShutsTheEditorThenReproves() async {
        for cause in ["network", "pin", "foreground"] {
            let rig = Rig()
            rig.gate.listen(to: rig.identity)
            await rig.open()
            switch cause {
            case "network": rig.identity.networkChanged()
            case "pin": rig.identity.pinChanged()
            default:
                rig.identity.appBackgrounded()
                rig.identity.appForegrounded()
            }
            await settle()
            XCTAssertEqual(.shut, rig.applied.first, "\(cause): shut first")
            XCTAssertGreaterThanOrEqual(rig.proofs, 1, "\(cause): then a fresh proof")
            XCTAssertEqual(.open, rig.gate.standing, "\(cause): reopened only because the proof was fresh")
            rig.gate.stopListening()
        }
    }

    func testAnEpochThatLeavesNoFreshProofLeavesTheEditorShut() async {
        let rig = Rig()
        rig.gate.listen(to: rig.identity)
        await rig.open()
        rig.fresh = false
        rig.identity.networkChanged()
        await settle()
        XCTAssertEqual(.shut, rig.gate.standing)
        XCTAssertEqual([.shut], rig.applied)
        rig.gate.stopListening()
    }

    // ---- leaving the foreground ----------------------------------------------

    /// Red without the fix: nothing shut the page when the app left, so its
    /// timers could fire on resume before the block was installed.
    func testLeavingTheForegroundShutsTheEditorAndOnlyAFreshProofReopensIt() async {
        let rig = Rig()
        rig.gate.listen(to: rig.identity)
        await rig.open()

        rig.identity.appBackgrounded()
        await settle()
        XCTAssertEqual(.shut, rig.gate.standing, "shut before the app can be suspended")
        XCTAssertEqual([.shut], rig.applied)

        // Nothing reopens it while away: not an epoch, not a plain reprove.
        rig.identity.networkChanged()
        await rig.gate.reprove()
        await settle()
        XCTAssertEqual(.shut, rig.gate.standing)
        XCTAssertEqual(0, rig.proofs, "no proof is taken while away")

        // Back, but the proof is not fresh: still shut.
        rig.fresh = false
        rig.identity.appForegrounded()
        await settle()
        XCTAssertGreaterThanOrEqual(rig.proofs, 1, "a proof is asked for on return")
        XCTAssertEqual(.shut, rig.gate.standing)

        // The next try finds the house, and only that opens it.
        rig.fresh = true
        await rig.time.advance(.seconds(31))
        XCTAssertEqual(.open, rig.gate.standing)
        rig.gate.stopListening()
    }

    func testAnInactiveBlipThatNeverReachedTheBackgroundDoesNotShutTheEditor() async {
        let rig = Rig()
        rig.gate.listen(to: rig.identity)
        await rig.open()
        rig.identity.appForegrounded()   // no departure before it
        await settle()
        XCTAssertEqual(.open, rig.gate.standing)
        XCTAssertTrue(rig.applied.isEmpty)
        rig.gate.stopListening()
    }

    /// Red without the fix: the departure was heard one main-actor hop late.
    func testTheShutOnLeavingHappensBeforeTheDepartureCallReturns() async {
        let rig = Rig()
        rig.gate.listen(to: rig.identity)
        await rig.open()
        rig.identity.appBackgrounded()
        XCTAssertEqual(.shut, rig.gate.standing, "no await between the departure and the shut")
        XCTAssertEqual([.shut], rig.applied)
        rig.gate.stopListening()
    }

    /// Red without the fix: a gate nobody minds was left open.
    func testStoppingListeningShutsTheGate() async {
        let rig = Rig()
        rig.gate.listen(to: rig.identity)
        await rig.open()
        rig.gate.stopListening()
        XCTAssertEqual(.shut, rig.gate.standing)
        XCTAssertEqual([.shut], rig.applied)
        rig.identity.networkChanged()
        await settle()
        XCTAssertEqual(.shut, rig.gate.standing, "and nothing reopens it")
    }

    /// Red without the flag: a reprove queued in the same turn reopened the
    /// page after `stopListening()`.
    func testAReproveQueuedBeforeStopListeningCannotReopenTheGate() async {
        let rig = Rig()
        rig.gate.listen(to: rig.identity)
        await rig.open()
        rig.identity.networkChanged()      // shuts, and queues a reprove
        rig.gate.stopListening()           // same turn
        await settle()
        XCTAssertEqual(.shut, rig.gate.standing)
        await rig.gate.reprove()
        XCTAssertEqual(.shut, rig.gate.standing, "stopped is final")
    }

    // ---- the ten minutes -----------------------------------------------------

    /// Red without the fix: nothing renewed the proof, so it lapsed at ten
    /// minutes under an open page that went on sending the token.
    func testTheProofIsRenewedBeforeItLapsedWithoutShuttingThePage() async {
        let rig = Rig()
        await rig.open()
        await rig.gate.reprove()   // starts the lease
        rig.applied.removeAll()
        rig.renewals = 0
        await rig.time.advance(.seconds(9 * 60))
        XCTAssertEqual(1, rig.renewals, "renewed at nine minutes")
        XCTAssertEqual(.open, rig.gate.standing)
        XCTAssertTrue(rig.applied.isEmpty, "never shut for a renewal that worked")
        await rig.time.advance(.seconds(9 * 60))
        XCTAssertEqual(2, rig.renewals, "and again nine minutes after that")
        XCTAssertTrue(rig.applied.isEmpty)
    }

    func testAFailedRenewalShutsThePageThenReproves() async {
        let rig = Rig()
        await rig.open()
        await rig.gate.reprove()
        rig.applied.removeAll()
        rig.proofs = 0
        rig.renewWorks = false
        rig.fresh = false
        await rig.time.advance(.seconds(9 * 60))
        XCTAssertEqual(.shut, rig.gate.standing)
        XCTAssertEqual([.shut], rig.applied)
        XCTAssertEqual(1, rig.proofs, "then it asks again")
    }

    func testARenewalThatNeverFinishesIsShutAtTheEndOfTheTenMinutes() async {
        let rig = Rig()
        let time = rig.time
        let hung = EditorEgressGate(
            admits: { rig.fresh },
            prove: { rig.proofs += 1 },
            apply: { rig.applied.append($0) },
            renew: { try? await time.sleep(.seconds(100_000)); return true },
            sleep: { try await time.sleep($0) }
        )
        await hung.reprove()
        XCTAssertEqual(.open, hung.standing)
        rig.applied.removeAll()
        await time.advance(.seconds(9 * 60))
        XCTAssertEqual(.open, hung.standing, "renewal still pending")
        rig.fresh = false   // the house stopped answering
        await time.advance(.seconds(55))
        XCTAssertEqual(.shut, hung.standing, "shut at the end of the proof")
        XCTAssertEqual(.shut, rig.applied.first)
    }
}

/// The identity gate's endings and its forced renewal.
final class IdentityGateEndingsTests: XCTestCase {

    private struct NoPins: IdentityGate.PinStore {
        func pinFor(_ key: String) -> ServerIdentity.Pin? { nil }
        func pin(_ key: String, _ pin: ServerIdentity.Pin) {}
        func mayPinOnFirstProof(_ key: String) -> Bool { false }
    }

    private let server = "http://10.0.0.9:6369"

    func testEveryEndingIsAnnounced() {
        let gate = IdentityGate(probe: { _, _ in nil }, pins: NoPins())
        let seen = Shared<[IdentityGate.Event]>([])
        let token = gate.onEvent { event in seen.mutate { $0.append(event) } }
        gate.networkChanged()
        gate.pinChanged()
        gate.appBackgrounded()
        gate.appForegrounded()
        XCTAssertEqual(
            [.epochChanged, .epochChanged, .leftForeground, .epochChanged, .returnedToForeground],
            seen.current
        )
        gate.removeEventSink(token)
        gate.networkChanged()
        XCTAssertEqual(5, seen.current.count, "a removed sink is not told")
    }

    /// Red without `renew`: a "renewal" took the cached verdict, so the new
    /// proof never started its own ten minutes.
    func testRenewTakesANewProofThatCountsItsTenMinutesFromNow() async throws {
        let now = Shared<Int64>(1_000_000)
        let probes = Shared<Int>(0)
        let gate = IdentityGate(
            probe: { _, _ in probes.mutate { $0 += 1 }; return TestIdentity.noIdentityBody },
            pins: NoPins(),
            network: { "net" },
            clock: { now.current }
        )
        let base = TokenScope.baseOf(server)!
        await gate.prepare(base)
        await gate.prepare(base)
        XCTAssertEqual(1, probes.current, "the cached proof stands")
        now.set(now.current + 9 * 60_000)
        await gate.prepare(base)
        XCTAssertEqual(1, probes.current, "prepare does not renew")
        let ok = await gate.renew(base)
        XCTAssertTrue(ok)
        XCTAssertEqual(2, probes.current, "renew asked the server")
        now.set(now.current + 2 * 60_000)   // 11 minutes after the first proof
        XCTAssertNotNil(gate.cachedVerdict(base), "the renewed proof is two minutes old")
    }

    func testARenewalThatCannotReachTheServerSaysNo() async {
        let gate = IdentityGate(
            probe: { _, _ in throw URLError(.cannotConnectToHost) },
            pins: NoPins(),
            network: { "net" }
        )
        let ok = await gate.renew(TokenScope.baseOf(server)!)
        XCTAssertFalse(ok)
    }
}

/// R8M-PHONES-1, second round: the video's ten minutes, and leaving the screen.
@MainActor
final class VideoProofEndingTests: XCTestCase {

    private func feed() -> VideoFeedModel {
        VideoFeedModel(videos: (0..<3).map {
            FeedVideo(key: "aa:v\($0).mp4", title: "v\($0)", streamPath: "/api/videos/stream?p=\($0)",
                      sizeBytes: 1, location: "v\($0)")
        }, startIndex: 0)
    }

    private func container() -> AppContainer {
        StubURLProtocol.reset()
        return AppContainer(
            store: InMemoryShellStore(serverURL: "http://10.0.0.42:6369", token: "household-abc"),
            vault: TokenVault(items: InMemoryKeychain()),
            lock: HouseholdLock(),
            clock: { 0 },
            configuration: StubURLProtocol.session(timeout: 1)
        )
    }

    private func loads(_ action: FeedAction) -> Int64? {
        if case .load(_, let ms) = action { return ms }
        return nil
    }

    /// Red without the fix: nothing renewed or dropped an item that played
    /// or looped past the proof's ten minutes.
    func testThePlayingItemIsRenewedWithNoReload() async {
        let feed = feed()
        let time = ManualTime()
        var renewals = 0
        var lost = 0
        feed.watchProof(in: container(), renew: { renewals += 1; return true }, sleep: { try await time.sleep($0) }) { lost += 1 }
        XCTAssertNotNil(loads(feed.settled(on: 0)))
        feed.proofTaken()
        await time.advance(.seconds(9 * 60))
        XCTAssertEqual(1, renewals)
        XCTAssertEqual(0, lost, "nothing dropped")
        XCTAssertEqual(.play, feed.settled(on: 0), "the same item: no reload, no pause")
        await time.advance(.seconds(9 * 60))
        XCTAssertEqual(2, renewals, "and the next ten minutes after that")
        XCTAssertEqual(0, lost)
        feed.stopWatchingProof()
        XCTAssertEqual(0, time.sleepers, "stopped with the feed")
    }

    func testAFailedRenewalDropsTheItem() async {
        let feed = feed()
        let time = ManualTime()
        var lost = 0
        feed.watchProof(in: container(), renew: { false }, sleep: { try await time.sleep($0) }) { lost += 1 }
        feed.settled(on: 0)
        feed.proofTaken()
        await time.advance(.seconds(9 * 60))
        XCTAssertEqual(1, lost, "the proof is gone and renewal failed: drop")
        feed.proofGone(atMs: 7_000)
        XCTAssertEqual(7_000, loads(feed.settled(on: 0)), "and it comes back at the same place")
        feed.stopWatchingProof()
    }

    func testARenewalThatNeverFinishesDropsTheItemAtTheEndOfTheTenMinutes() async {
        let feed = feed()
        let time = ManualTime()
        var lost = 0
        feed.watchProof(
            in: container(),
            renew: { try? await time.sleep(.seconds(100_000)); return true },
            sleep: { try await time.sleep($0) }
        ) { lost += 1 }
        feed.settled(on: 0)
        feed.proofTaken()
        await time.advance(.seconds(9 * 60))
        XCTAssertEqual(0, lost)
        await time.advance(.seconds(55))
        XCTAssertEqual(1, lost)
        feed.stopWatchingProof()
    }

    /// Red without the fix: leaving only paused, so an item whose address
    /// carries the token sat in the player while the app could be suspended.
    func testLeavingTheForegroundDropsTheItemAndTheReturnLoadsItAtTheSavedPlace() {
        let feed = feed()
        feed.settled(on: 0)
        XCTAssertTrue(feed.leftForeground(atMs: 31_000), "there is an item to drop")
        XCTAssertFalse(feed.leftForeground(atMs: 0), "a second leave drops nothing and saves nothing")
        XCTAssertTrue(feed.droppedOnLeaving)
        XCTAssertTrue(feed.returnedToForeground())
        XCTAssertFalse(feed.returnedToForeground(), "spent by the call")
        XCTAssertEqual(31_000, loads(feed.settled(on: 0)), "re-proved and reloaded where it was")
    }

    func testAPlayingVideoStillComesBackPlayingAfterInactiveThenBackground() {
        let pause = BackgroundPause()
        XCTAssertTrue(pause.onLeave(playing: true))   // .inactive: pauses it
        XCTAssertFalse(pause.onLeave(playing: false), "the .background that follows sees it paused")
        XCTAssertTrue(pause.onReturn(), "it was playing when the app was left")
        XCTAssertFalse(pause.onReturn())
    }

    /// Red without the second read: an epoch that moved while the player held
    /// nothing (so the drop had nothing to drop) did not stale the activation.
    func testAnAddressMintedAcrossAGateEpochIsNotCurrent() {
        let feed = feed()
        let container = container()
        let mark = feed.markProof(in: container)
        XCTAssertTrue(feed.proofIsCurrent(mark, in: container))
        container.identity.pinChanged()
        XCTAssertFalse(feed.proofIsCurrent(mark, in: container))
        XCTAssertTrue(feed.proofIsCurrent(mark.model), "the model's own epoch did not move")
        let again = feed.markProof(in: container)
        feed.proofGone(atMs: 0)
        XCTAssertFalse(feed.proofIsCurrent(again, in: container))
    }

    /// Red without the fix: the forced renewal's answer was thrown away and
    /// the address was made under the cached proof, which could have up to a
    /// minute left, and the ten minutes started from there.
    func testAFailedRenewalWithAnOldProofStillValidMakesNoAddress() async throws {
        let container = container()
        let up = Shared<Bool>(true)
        StubURLProtocol.dispatch { request in
            if request.url?.path == "/api/health" {
                if !up.current { return .init(error: URLError(.cannotConnectToHost)) }
                return .json(TestIdentity.noIdentityBody)
            }
            return .json("{}")
        }
        let first = try await VideoStream.url(for: "/api/videos/stream?p=0", in: container)
        XCTAssertTrue(first.absoluteString.contains("device_token="), "a proof just taken makes an address")
        // The cached proof still stands (the container's clock does not move).
        XCTAssertNotNil(container.identity.cachedVerdict(TokenScope.baseOf("http://10.0.0.42:6369")!))
        up.set(false)
        do {
            let url = try await VideoStream.url(for: "/api/videos/stream?p=0", in: container)
            XCTFail("an address was made on the old proof: \(url)")
        } catch {
            // No address, so the view loads nothing and starts no lease.
        }
        let feed = feed()
        let time = ManualTime()
        feed.watchProof(in: container, renew: { true }, sleep: { try await time.sleep($0) }) {}
        await settle()
        XCTAssertEqual(0, time.sleepers, "no lease runs until proofTaken()")
        feed.stopWatchingProof()
    }

    /// Red without the fix: an activation that began after the app left asked
    /// for an address and loaded it while backgrounded.
    func testAnActivationThatStartsAfterLeavingAsksForNoAddressAndTheReturnActivatesIt() {
        let feed = feed()
        XCTAssertTrue(feed.activationAllowed())
        XCTAssertFalse(feed.leftForeground(atMs: 0), "nothing loaded yet")
        XCTAssertFalse(feed.activationAllowed(), "off screen: no address is asked for")
        XCTAssertTrue(feed.offScreen)
        XCTAssertTrue(feed.returnedToForeground(), "the return activates it")
        XCTAssertFalse(feed.offScreen)
        XCTAssertTrue(feed.activationAllowed())
        XCTAssertNotNil(loads(feed.settled(on: 0)))
    }

    func testAnAddressMadeAcrossLeavingIsNotLoadedAndTheReturnReloadsAtTheSavedPlace() {
        let feed = feed()
        XCTAssertNotNil(loads(feed.settled(on: 0)))   // the activation is waiting on its address
        XCTAssertTrue(feed.leftForeground(atMs: 12_000))
        XCTAssertFalse(feed.activationAllowed(resumeAtMs: 12_000), "the address arrived off screen: not loaded")
        XCTAssertTrue(feed.returnedToForeground())
        XCTAssertEqual(12_000, loads(feed.settled(on: 0)), "reloaded afresh where it was")
    }

    /// Red without the fix: a feed built while the app was already in the
    /// background started on screen, and its first activation loaded.
    func testAFeedBuiltOffScreenRefusesItsFirstActivationAndTheReturnActivatesIt() {
        let gate = IdentityGate(probe: { _, _ in nil }, pins: NoPinsForFeed())
        gate.appBackgrounded()
        XCTAssertTrue(gate.isBackgrounded)
        let feed = VideoFeedModel(
            videos: (0..<2).map {
                FeedVideo(key: "aa:v\($0).mp4", title: "v\($0)", streamPath: "/p\($0)", sizeBytes: 1, location: "v\($0)")
            },
            startIndex: 0,
            offScreen: gate.isBackgrounded
        )
        XCTAssertFalse(feed.activationAllowed(), "its first activation asks for nothing")
        XCTAssertTrue(feed.returnedToForeground(), "the return activates it")
        XCTAssertTrue(feed.activationAllowed())
        gate.appForegrounded()
        XCTAssertFalse(gate.isBackgrounded)
    }

    /// Red without the fix: a feed built off screen came back paused, though
    /// it was opened to play.
    func testAFeedBuiltOffScreenReturnsWithPlayIntent() {
        func make(offScreen: Bool) -> VideoFeedModel {
            VideoFeedModel(
                videos: [FeedVideo(key: "aa:v0.mp4", title: "v0", streamPath: "/p0", sizeBytes: 1, location: "v0")],
                startIndex: 0,
                offScreen: offScreen
            )
        }
        let off = make(offScreen: true)
        XCTAssertFalse(off.activationAllowed())
        XCTAssertTrue(off.returnedToForeground())
        XCTAssertTrue(off.playOnReturn(wasPlaying: false), "opened to play: it plays on return")
        off.proofTaken()
        XCTAssertFalse(off.playOnReturn(wasPlaying: false), "once loaded, a pause is the person's")
        XCTAssertFalse(make(offScreen: false).playOnReturn(wasPlaying: false), "a feed that was on screen and paused stays paused")
        XCTAssertTrue(make(offScreen: false).playOnReturn(wasPlaying: true))
    }

    private struct NoPinsForFeed: IdentityGate.PinStore {
        func pinFor(_ key: String) -> ServerIdentity.Pin? { nil }
        func pin(_ key: String, _ pin: ServerIdentity.Pin) {}
        func mayPinOnFirstProof(_ key: String) -> Bool { false }
    }

    func testThreeRoundsOfAMovingProofShowALine() {
        let feed = feed()
        XCTAssertNil(feed.refusal)
        feed.proofKeptMoving()
        XCTAssertNotNil(feed.refusal)
        XCTAssertFalse(feed.refusal?.title.isEmpty ?? true)
    }

    func testAnIdentityEpochReachesTheFeed() async {
        let feed = feed()
        let container = container()
        var lost = 0
        feed.watchProof(in: container) { lost += 1 }
        container.identity.pinChanged()
        for _ in 0..<100 where lost < 1 { try? await Task.sleep(for: .milliseconds(20)) }
        XCTAssertEqual(1, lost)
        feed.stopWatchingProof()
    }
}
