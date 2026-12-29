import DomovoiKit
import SwiftUI

/// Away chat's stage as it shows now (1.6.2): the status's state (a plain
/// "connecting" only after a second), its slow line in time, and "Connected to
/// your house" once after a real wait. Nothing when there is nothing to say.
///
/// The time-based changes are a `TimelineView` on an explicit schedule of the
/// moments something changes (``ChatStageState/deadlines(_:now:)``): no timer,
/// no task, nothing running while a state sits. The house's countdown becomes
/// an end time once per state, so those moments are steady and the view is
/// never rebuilt (a sheet stays open, an announcement isn't said again) just
/// because a second went by.
///
/// "Try now" is one request (`onTryNow`, never a message), is off while it
/// runs and, if it failed, says so again. "OK" folds a full stage to the
/// strip. "Don't send" is offered only when `onDontSend` is (exactly one
/// message waits).
struct ChatStagePanel: View {

    /// The clock and the "Try now" state, shared by every panel of this chat.
    let state: ChatStageState
    let status: ChatStatus
    /// The house's countdown, seconds from now, if it gave one.
    var secondsLeft: Int?
    /// The whole stage (an empty conversation or list) or the strip.
    var full: Bool
    /// Nil: there is no link to try, and Try now isn't offered.
    var onTryNow: (() async -> AwayTryResult)?
    var onDontSend: (() -> Void)?

    @State private var dismissed: Stage?
    @State private var tryTask: Task<Void, Never>?

    private static func nowMs() -> Int64 { Int64(Date().timeIntervalSince1970 * 1000) }

    var body: some View {
        let marks = state.deadlines(status, now: Self.nowMs())
        TimelineView(.explicit([Date()] + marks.map { Date(timeIntervalSince1970: Double($0) / 1000) })) { _ in
            if let v = state.view(status, now: Self.nowMs()) { panel(v) }
        }
        // Keyed on the state, never on the moments or the countdown.
        .id("\(status.view?.stage.wire ?? "-")|\(status.connected)")
        .onChange(of: status, initial: true) { _, new in state.update(new, secondsLeft: secondsLeft, now: Self.nowMs()) }
        .onChange(of: secondsLeft) { _, _ in state.update(status, secondsLeft: secondsLeft, now: Self.nowMs()) }
        .onChange(of: status.view?.stage) { _, _ in dismissed = nil }
        .onDisappear { tryTask?.cancel() }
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
            enabled: { $0 != .tryNow || !state.trying },
            trying: state.trying
        ) { a in
            switch a {
            case .tryNow: tryNow()
            case .dontSend: onDontSend?()
            case .ok: dismissed = v.stage
            default: break
            }
        }
    }

    /// The result of a try the person pressed is always shown and said, even
    /// if the state changed while it ran: it lands on the state the screen is
    /// in when it ends. No link, no try, and nothing says one happened.
    private func tryNow() {
        guard let onTryNow, state.beginTry() else { return }
        tryTask = Task { @MainActor in
            let result = await onTryNow()
            state.endTry(result, now: Self.nowMs())
        }
    }
}
