import Foundation
import XCTest
@testable import DomovoiKit

/// R8M-PHONES-1: a video's address carries the household token, so it is not
/// usable after the proof it was made under is gone.
@MainActor
final class VideoFeedProofTests: XCTestCase {

    private func feed() -> VideoFeedModel {
        VideoFeedModel(videos: (0..<3).map {
            FeedVideo(key: "aa:v\($0).mp4", title: "v\($0)", streamPath: "/api/videos/stream?p=\($0)",
                      sizeBytes: 1, location: "v\($0)")
        }, startIndex: 0)
    }

    private func loads(_ action: FeedAction) -> Int64? {
        if case .load(_, let ms) = action { return ms }
        return nil
    }

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    private func makeContainer(_ store: InMemoryShellStore) -> AppContainer {
        AppContainer(
            store: store,
            vault: TokenVault(items: InMemoryKeychain()),
            lock: HouseholdLock(),
            clock: { 0 },
            configuration: StubURLProtocol.session(timeout: 1)
        )
    }

    /// Red without the fix: the same page answered `.play`, replaying the
    /// item minted under the old proof.
    func testNoItemFromTheOldProofIsPlayedAgain() {
        let feed = feed()
        XCTAssertNotNil(loads(feed.settled(on: 0)))
        XCTAssertEqual(.play, feed.settled(on: 0), "held and proved: no reload")
        feed.proofGone(atMs: 42_000)
        let again = feed.settled(on: 0)
        XCTAssertNotEqual(.play, again)
        XCTAssertEqual(42_000, loads(again), "a new item, picking up where the old one was")
    }

    /// The load is what goes through `VideoStream.url`, which awaits the
    /// gate: a `.load` is the only answer after the loss, and it is repeated
    /// for every loss.
    func testTheNextActivationAsksTheGateAgainEveryTime() {
        let feed = feed()
        feed.settled(on: 0)
        for round in 1...3 {
            feed.proofGone(atMs: Int64(round) * 1000)
            XCTAssertEqual(Int64(round) * 1000, loads(feed.settled(on: 0)), "round \(round)")
            XCTAssertEqual(.play, feed.settled(on: 0))
        }
    }

    func testAnActivationBegunUnderTheOldProofMayNotHandOverItsAddress() {
        let feed = feed()
        feed.settled(on: 0)
        let epoch = feed.proofEpoch
        XCTAssertTrue(feed.proofIsCurrent(epoch))
        feed.proofGone(atMs: 0)
        XCTAssertFalse(feed.proofIsCurrent(epoch))
    }

    func testAnotherPageAfterTheLossStartsFromItsOwnPosition() {
        let feed = feed()
        feed.settled(on: 0)
        feed.proofGone(atMs: 9_000)
        XCTAssertEqual(0, loads(feed.settled(on: 1)))
        feed.proofGone(atMs: 3_000)
        XCTAssertEqual(0, loads(feed.settled(on: 2)), "the old resume point belongs to the old page")
    }

    func testExternalPlaybackIsOffWhileTheAddressCarriesTheToken() {
        XCTAssertFalse(FeedRules.allowsExternalPlayback)
    }

    /// A network change and a server switch both reach the feed.
    func testNetworkChangeAndServerSwitchReachTheFeed() async {
        let store = InMemoryShellStore(serverURL: "http://10.0.0.42:6369", token: "household-abc")
        let container = makeContainer(store)
        let feed = feed()
        var lost = 0
        feed.watchProof(in: container) { lost += 1 }
        // The first picture is not a change (`NetworkWatch.recompute`).
        container.network.seen(.path, "default") { facts in
            var next = facts
            next.status = "satisfied"
            next.addresses = ["192.168.1.5/24"]
            return next
        }
        container.network.seen(.path, "default") { facts in
            var next = facts
            next.addresses = ["10.1.2.3/24"]
            return next
        }
        for _ in 0..<100 where lost < 1 { try? await Task.sleep(for: .milliseconds(20)) }
        XCTAssertEqual(1, lost, "network change")
        let before = container.selectionSinkCount
        store.trustServer("http://10.0.0.43:6369", identity: nil)
        XCTAssertTrue(store.setServerURL("http://10.0.0.43:6369"))
        for _ in 0..<100 where lost < 2 { try? await Task.sleep(for: .milliseconds(20)) }
        XCTAssertEqual(2, lost, "server switch")
        feed.stopWatchingProof()
        XCTAssertEqual(before - 1, container.selectionSinkCount, "removed with the feed")
    }
}
