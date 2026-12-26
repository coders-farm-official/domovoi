import DomovoiKit
import SwiftUI

/// Away chat's stage as it shows now (1.6.2): the status's state (a plain
/// "connecting" only after a second), its slow line in time, and "Connected to
/// your house" once after a real wait. Nothing when there is nothing to say.
///
/// The time-based changes are a `TimelineView` on an explicit schedule of the
/// moments something changes (``ChatStageClock/deadlines(_:readyAt:now:)``):
/// no timer, no task, nothing running while a state sits.
///
/// "Try now" does one read-only request (`onTryNow`, never a message), is off
/// while it runs and, if it failed, says so again. "OK" folds a full stage to
/// the strip. "Don't send" is offered only when `onDontSend` is (exactly one
/// message waits).
struct ChatStagePanel: View {

    let status: ChatStatus
    /// The house's countdown, seconds from now, if it gave one.
    var secondsLeft: Int?
    /// The whole stage (an empty conversation or list) or the strip.
    var full: Bool
    var onTryNow: (() async -> Bool)?
    var onDontSend: (() -> Void)?

    @State private var clock = ChatStageClock()
    @State private var dismissed: Stage?
    @State private var trying = false
    @State private var failed = 0
    @State private var tryTask: Task<Void, Never>?

    private static func nowMs() -> Int64 { Int64(Date().timeIntervalSince1970 * 1000) }

    private var readyAt: Int64? { secondsLeft.map { Self.nowMs() + Int64($0) * 1000 } }

    var body: some View {
        // All of this state's moments, so the list is steady while it sits.
        let marks = clock.deadlines(status, readyAt: readyAt, now: 0)
        TimelineView(.explicit([Date()] + marks.map { Date(timeIntervalSince1970: Double($0) / 1000) })) { _ in
            if let v = shown() { panel(v) }
        }
        .id("\(status.view?.stage.wire ?? "-")|\(status.connected)|\(marks)")
        .onChange(of: status, initial: true) { _, new in clock.update(new, now: Self.nowMs()) }
        .onChange(of: status.view?.stage) { _, _ in
            failed = 0
            dismissed = nil
        }
        .onDisappear { tryTask?.cancel() }
    }

    private func shown() -> StageView? {
        guard var v = clock.view(status, readyAt: readyAt, now: Self.nowMs()) else { return nil }
        v.retried = trying ? 0 : failed
        return v
    }

    @ViewBuilder private func panel(_ v: StageView) -> some View {
        let strip = !full || dismissed == v.stage
        HouseStageView(
            view: v,
            size: strip ? .strip : .full,
            actions: v.actions.filter { a in
                switch a {
                case .dontSend: return onDontSend != nil
                case .tryNow: return onTryNow != nil
                // Folds the stage away; a strip has nothing to fold.
                case .ok: return !strip
                default: return true
                }
            },
            enabled: { $0 != .tryNow || !trying },
            trying: trying
        ) { a in
            switch a {
            case .tryNow: tryNow(v.stage)
            case .dontSend: onDontSend?()
            case .ok: dismissed = v.stage
            default: break
            }
        }
    }

    private func tryNow(_ stage: Stage) {
        guard !trying, let onTryNow else { return }
        trying = true
        tryTask = Task { @MainActor in
            let ok = await onTryNow()
            trying = false
            if !ok && status.view?.stage == stage { failed += 1 }
        }
    }
}
