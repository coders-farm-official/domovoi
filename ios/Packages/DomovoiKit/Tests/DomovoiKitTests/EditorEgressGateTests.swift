import Foundation
import XCTest
@testable import DomovoiKit

/// R8M-PHONES-2: the editor page keeps the token, so its requests must be
/// refused whenever the identity gate's proof is not fresh for the current
/// server (Android's per-request `tokenForDownload`).
@MainActor
final class EditorEgressGateTests: XCTestCase {

    @MainActor private final class Rig {
        var fresh = true
        var proofs = 0
        var applied: [EditorEgressGate.Standing] = []
        var onProve: (() -> Void)?
        lazy var gate = EditorEgressGate(
            admits: { [unowned self] in self.fresh },
            prove: { [unowned self] in self.proofs += 1; self.onProve?() },
            apply: { [unowned self] in self.applied.append($0) }
        )
    }

    func testStartsOpenBecauseTheHandoffWasProved() {
        XCTAssertEqual(.open, Rig().gate.standing)
    }

    /// Red without the fix: nothing shut the page on a network change.
    func testProofGoneRefusesRequestsAtOnceBeforeAnythingIsAsked() {
        let rig = Rig()
        rig.gate.proofGone()
        XCTAssertEqual(.shut, rig.gate.standing)
        XCTAssertEqual([.shut], rig.applied)
        XCTAssertEqual(0, rig.proofs, "shut first, ask afterwards")
    }

    func testStaysShutWhenTheNewNetworkProvesNothing() async {
        let rig = Rig()
        rig.gate.proofGone()
        rig.fresh = false
        await rig.gate.reprove()
        XCTAssertEqual(1, rig.proofs)
        XCTAssertEqual(.shut, rig.gate.standing)
    }

    func testOpensAgainOnlyOnceTheProofIsFresh() async {
        let rig = Rig()
        rig.gate.proofGone()
        await rig.gate.reprove()
        XCTAssertEqual(.open, rig.gate.standing)
        XCTAssertEqual([.shut, .open], rig.applied)
    }

    /// An inputs change with no fresh proof (`.unproven`, a moved server)
    /// shuts a gate that was open.
    func testReproveShutsAnOpenGateThatIsNoLongerAdmitted() async {
        let rig = Rig()
        rig.fresh = false
        await rig.gate.reprove()
        XCTAssertEqual(.shut, rig.gate.standing)
    }

    func testAReproveThatWasOverTakenByANewerLossDoesNotReopen() async {
        let rig = Rig()
        rig.gate.proofGone()
        rig.onProve = { rig.gate.proofGone() }
        await rig.gate.reprove()
        XCTAssertEqual(.shut, rig.gate.standing)
    }
}
