import XCTest
@testable import DomovoiKit

/// "Upgrade all" (contract §8): one satellite at a time, each waited for
/// (at most six minutes) until `GET /api/rooms` shows it back, and each
/// one's outcome said. Driven by a fake server and a fake clock.
@MainActor
final class RoomUpgradeAllTests: XCTestCase {

    /// A satellite as the rooms read reports it.
    private func sat(_ id: String, connected: Bool, version: String?, codes: [String] = []) -> HouseSatellite {
        HouseSatellite(
            satelliteID: id, connected: connected, version: version,
            health: SatelliteHealth(
                state: codes.isEmpty ? "ok" : "warn", label: "",
                reasons: codes.map { SatelliteHealthReason(code: $0, label: $0, severity: "warn") }
            )
        )
    }

    private func doc(_ sats: [HouseSatellite]) -> HouseRoomsDoc {
        HouseRoomsDoc(rooms: [HouseRoom(roomID: "kitchen", name: "Kitchen", satellites: sats)])
    }

    /// The fake house: what each upgrade answers, what each rooms read
    /// answers (a script per satellite being upgraded), and the order of
    /// every call, so the sequencing can be read back.
    private final class FakeHouse: @unchecked Sendable {
        let lock = NSLock()
        var log: [String] = []
        var current: String?
        /// Per satellite: the answers its reads give, in turn (the last one
        /// repeats).
        var reads: [String: [HouseRoomsDoc?]] = [:]
        var refusals: [String: Error] = [:]
        let clock = Shared<Int64>(0)

        func deps() -> RoomUpgradeAllDeps {
            RoomUpgradeAllDeps(
                upgrade: { id in
                    try self.lock.withLock {
                        self.log.append("upgrade \(id)")
                        if let e = self.refusals[id] { throw e }
                        self.current = id
                        return "new1234"
                    }
                },
                readRooms: {
                    self.lock.withLock {
                        guard let id = self.current else { return nil }
                        self.log.append("read \(id)")
                        var list = self.reads[id] ?? [nil]
                        let next = list.first ?? nil
                        if list.count > 1 { list.removeFirst() }
                        self.reads[id] = list
                        return next
                    }
                },
                now: { self.clock.current },
                sleep: { ms in self.clock.advance(ms) }
            )
        }
    }

    private func failure(_ status: Int) -> DomovoiError {
        let f = ApiFailure(status: status, message: "\(status): no")
        return status == 401 || status == 403 ? .refused(f) : .httpError(f)
    }

    func testEachOneIsUpgradedOnlyOnceTheLastIsBack() async {
        let house = FakeHouse()
        house.reads["a"] = [
            doc([sat("a", connected: false, version: "old", codes: ["upgrading"])]),
            doc([sat("a", connected: false, version: "old", codes: ["upgrading"])]),
            doc([sat("a", connected: true, version: "new1234")]),
        ]
        house.reads["b"] = [doc([sat("b", connected: true, version: "new1234")])]
        let run = RoomUpgradeAll(deps: house.deps())

        let said = await run.run([(id: "a", name: "Kitchen Pi"), (id: "b", name: "Kitchen phone")])

        XCTAssertEqual(["upgrade a", "read a", "read a", "read a", "upgrade b", "read b"], house.log,
                       "b starts only after a is back on the new code")
        XCTAssertEqual([.done, .done], run.results.map(\.outcome))
        XCTAssertEqual("Upgraded 2 of 2", said)
        XCTAssertFalse(run.busy)
        XCTAssertTrue(run.finished)
        XCTAssertEqual(RoomUpgradeAll.pollMs * 2, house.clock.current, "three seconds between reads")
    }

    func testRolledBackAndOldCodeAreSaidAndTheNextStillGoes() async {
        let house = FakeHouse()
        house.reads["a"] = [doc([sat("a", connected: true, version: "old", codes: ["upgrade_rolled_back"])])]
        house.reads["b"] = [doc([sat("b", connected: true, version: "old")])]
        let run = RoomUpgradeAll(deps: house.deps())

        let said = await run.run([(id: "a", name: "Kitchen Pi"), (id: "b", name: "Kitchen phone")])

        XCTAssertEqual([.rolledBack, .oldCode], run.results.map(\.outcome))
        XCTAssertEqual(
            "Upgraded 0 of 2 · Kitchen Pi came back on its old code (its logs on the dashboard say why)"
                + " · Kitchen phone is still on its old code (its logs on the dashboard say why)",
            said
        )
    }

    func testOneThatDidNotComeBackIsSaidAfterSixMinutesAtMost() async {
        let house = FakeHouse()
        house.reads["a"] = [doc([sat("a", connected: false, version: "old", codes: ["upgrading"])])]
        house.reads["b"] = [doc([sat("b", connected: false, version: "old")])]
        let run = RoomUpgradeAll(deps: house.deps())

        let said = await run.run([(id: "a", name: "Kitchen Pi"), (id: "b", name: "Kitchen phone")])

        XCTAssertEqual([.timeout, .notBack], run.results.map(\.outcome))
        XCTAssertGreaterThan(house.clock.current, RoomUpgradeAll.waitMs)
        XCTAssertLessThanOrEqual(house.clock.current, RoomUpgradeAll.waitMs + RoomUpgradeAll.pollMs,
                                 "it stops waiting at the limit, not long after")
        XCTAssertTrue(house.log.contains("upgrade b"), "the next one goes ahead")
        XCTAssertEqual(
            "Upgraded 0 of 2 · Kitchen Pi no word within 6 minutes · Kitchen phone didn’t come back yet",
            said
        )
    }

    func testA409IsAlreadyUpgradingAndASignInThatDidNotHappenStops() async {
        let house = FakeHouse()
        house.refusals["a"] = failure(409)
        house.reads["b"] = [doc([sat("b", connected: true, version: "new1234")])]
        let run = RoomUpgradeAll(deps: house.deps())

        let said = await run.run([(id: "a", name: "Kitchen Pi"), (id: "b", name: "Kitchen phone")])
        XCTAssertEqual([.already, .done], run.results.map(\.outcome))
        XCTAssertEqual("Upgraded 1 of 2 · Kitchen Pi was already upgrading", said)

        let refused = FakeHouse()
        refused.refusals["a"] = failure(403)
        let stopped = RoomUpgradeAll(deps: refused.deps())
        let words = await stopped.run([(id: "a", name: "Kitchen Pi"), (id: "b", name: "Kitchen phone")])
        XCTAssertEqual(["upgrade a"], refused.log, "the rest would be refused too")
        XCTAssertEqual([.refused], stopped.results.map(\.outcome))
        XCTAssertEqual("Upgraded 0 of 2 · Kitchen Pi refused", words)
    }

    func testTheTargetsAreTheConnectedOnesTheServerSaysAreBehind() {
        let room = HouseRoom(roomID: "kitchen", name: "Kitchen", satellites: [
            sat("a", connected: true, version: "old", codes: ["needs_upgrade"]),
            sat("b", connected: false, version: "old", codes: ["needs_upgrade"]),
            sat("c", connected: true, version: "new"),
        ])
        XCTAssertEqual(["a"], roomUpgradeTargets(room).map(\.satelliteID))
    }

    func testTheWatchReadsTheRoomsAnswer() {
        XCTAssertEqual(.running, roomUpgradeWatch(nil, satelliteID: "a", expected: "n"))
        XCTAssertEqual(.running, roomUpgradeWatch(doc([sat("a", connected: true, version: "n", codes: ["upgrading"])]),
                                                  satelliteID: "a", expected: "n"))
        XCTAssertEqual(.notBack, roomUpgradeWatch(doc([sat("a", connected: false, version: "o")]),
                                                  satelliteID: "a", expected: "n"))
        XCTAssertEqual(.done, roomUpgradeWatch(doc([sat("a", connected: true, version: nil)]),
                                               satelliteID: "a", expected: "n"))
        XCTAssertEqual("abc1234", roomUpgradeExpectedSha(Data(#"{"expected_sha":"abc1234","upgrade":{}}"#.utf8)))
        XCTAssertNil(roomUpgradeExpectedSha(Data("{}".utf8)))
    }

    func testTheDashboardsWords() {
        XCTAssertEqual("1 satellite here needs an upgrade.", RoomUpgradeAllWords.pending(1))
        XCTAssertEqual("2 satellites here need an upgrade.", RoomUpgradeAllWords.pending(2))
        XCTAssertEqual("Upgrading Kitchen Pi (1 of 2)…", RoomUpgradeAllWords.progress(name: "Kitchen Pi", index: 0, total: 2))
        XCTAssertEqual("1:05", RoomUpgradeAllWords.clock(65_400))
        XCTAssertEqual(
            "One satellite at a time, each once the last is back. While one restarts the room may stop listening for a moment.",
            RoomUpgradeAllWords.note
        )
        XCTAssertTrue(RoomUpgradeAllWords.confirm(names: ["Kitchen Pi"], roomName: "Kitchen")
            .hasPrefix("Upgrade 1 satellite in the Kitchen?\n\nKitchen Pi\n\nOne at a time:"))
        XCTAssertTrue(RoomUpgradeAllWords.confirm(names: ["a", "b"], roomName: "Kitchen")
            .contains("While one restarts the room may stop listening for a moment."))
    }
}
