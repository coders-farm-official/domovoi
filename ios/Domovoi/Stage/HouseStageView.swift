import DomovoiKit
import SwiftUI
import UIKit

/// Where a stage is drawn: the whole picture (an empty conversation or list,
/// the call screen, the "can't call" sheet) or a small strip above messages
/// or chats.
enum HouseStageSize { case full, strip }

/// What a screen reader has already been told: said once per state across the
/// screens that show it, and not again within 30 s.
@MainActor
final class StageAnnouncer {
    static let shared = StageAnnouncer()
    private var memory = StageAnnounceMemory()

    func shouldSay(_ key: String, now: Int64) -> Bool { memory.shouldAnnounce(key, now: now) }
}

/// The house stage (1.6.2): the picture, the badge, the headline, one "what's
/// next" line and the state's buttons. "Why is this slow?" and "What can I
/// do?" open their own short sheets; every other button goes to `onAction`.
/// `actions` is what to offer (a button that can't change anything is left
/// out by the caller).
///
/// VoiceOver: the picture is hidden; the badge, headline and next line are
/// one element, "{badge}. {headline}. {next}", announced politely after a
/// state has lasted a second, not if the same chat state was said in the last
/// 30 s (call states always are), never a countdown or an animation.
struct HouseStageView: View {

    let view: StageView
    var size: HouseStageSize = .full
    var actions: [StageAction]?
    var enabled: (StageAction) -> Bool = { _ in true }
    var muted = false
    var speaker = false
    /// "Try now" is running: the button says so.
    var trying = false
    /// False: a still picture (a strip that isn't the point of the screen).
    var animate = true
    var onAction: (StageAction) -> Void = { _ in }

    @Environment(\.dynamicTypeSize) private var type
    @State private var sheet: StageAction?
    @State private var keyboardUp = false

    private var shown: [StageAction] { actions ?? view.actions }
    private var lines: [String] { view.nextLines }

    private var artHeight: CGFloat? {
        if type >= .accessibility3 { return nil }
        if type >= .accessibility1 { return 80 }
        return 168
    }

    var body: some View {
        Group {
            switch size {
            case .strip: strip
            case .full: full
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillShowNotification)) { _ in keyboardUp = true }
        .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillHideNotification)) { _ in keyboardUp = false }
        .onChange(of: shown) { _, now in
            // A sheet closed once the state on screen no longer offers it.
            if let s = sheet, !now.contains(s) { sheet = nil }
        }
        .sheet(item: $sheet) { which in StageExplainSheet(action: which) }
        .task(id: announceKey) { await announce() }
    }

    // MARK: sizes

    private var full: some View {
        // Words and buttons scroll when they don't fit, and are never cut.
        ScrollView {
            VStack(spacing: 10) {
                if let artHeight {
                    StageArtView(scene: view.stage.scene)
                        .frame(maxWidth: 320, maxHeight: artHeight)
                }
                words(centred: true, lines: lines)
                buttons(centred: true)
            }
            .padding(8)
            .frame(maxWidth: .infinity)
        }
        .scrollBounceBehavior(.basedOnSize)
        .fixedSize(horizontal: false, vertical: true)
        .frame(maxHeight: UIScreen.main.bounds.height * 0.7)
    }

    private var strip: some View {
        ScrollView {
            HStack(alignment: .center, spacing: 10) {
                if type < .accessibility1 {
                    StageArtView(scene: view.stage.scene, animate: animate && !keyboardUp)
                        .frame(width: 84, height: 44)
                }
                VStack(alignment: .leading, spacing: 2) {
                    // With the keyboard up there is room for the badge and the
                    // headline only; a screen reader still hears the rest.
                    words(centred: false, lines: keyboardUp ? [] : lines)
                    if !keyboardUp { buttons(centred: false) }
                }
                Spacer(minLength: 0)
            }
            .padding(.vertical, 4)
        }
        .frame(minHeight: 56, maxHeight: keyboardUp ? 96 : max(56, UIScreen.main.bounds.height * 0.3))
        .fixedSize(horizontal: false, vertical: true)
    }

    // MARK: words

    private func words(centred: Bool, lines: [String]) -> some View {
        VStack(alignment: centred ? .center : .leading, spacing: centred ? 8 : 2) {
            StageBadgeChip(badge: view.stage.badge, tone: view.stage.tone, word: view.stage.badgeWord)
            Text(verbatim: view.headline)
                .font(centred ? .title3.weight(.semibold) : .subheadline.weight(.semibold))
                .multilineTextAlignment(centred ? .center : .leading)
                .fixedSize(horizontal: false, vertical: true)
            if !lines.isEmpty {
                Text(verbatim: lines.joined(separator: "\n"))
                    .font(centred ? .body : .footnote)
                    .foregroundStyle(Color.fgMuted)
                    .multilineTextAlignment(centred ? .center : .leading)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: centred ? 320 : .infinity, alignment: centred ? .center : .leading)
            }
        }
        .frame(maxWidth: .infinity, alignment: centred ? .center : .leading)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(view.spoken)
        .accessibilityAddTraits(.isHeader)
    }

    // MARK: buttons

    @ViewBuilder private func buttons(centred: Bool) -> some View {
        if !shown.isEmpty {
            StageFlow(spacing: 8, centred: centred) {
                ForEach(shown, id: \.self) { a in button(a) }
            }
        }
    }

    @ViewBuilder private func button(_ a: StageAction) -> some View {
        let label = stageActionTitle(a, muted: muted, speaker: speaker, trying: trying)
        let primary = a == .tryNow || a == .tryAgain || a == .answer || (a == .sendMessage && view.stage == .callBlocked)
        let quiet = a == .whySlow || a == .whatCanIDo || (a == .close && view.stage.actions.count > 1)
        let go = { act(a) }
        if primary {
            Button(label, action: go).buttonStyle(BrandFillButtonStyle()).frame(minHeight: 44).disabled(!enabled(a))
        } else if a == .decline || a == .hangUp {
            Button(label, role: .destructive, action: go).buttonStyle(DangerFillButtonStyle()).frame(minHeight: 44).disabled(!enabled(a))
        } else if quiet {
            Button(action: go) { Text(label).underline().foregroundStyle(Color.fgMuted) }
                .buttonStyle(.plain).frame(minHeight: 44).disabled(!enabled(a))
        } else {
            Button(label, action: go).buttonStyle(.bordered).frame(minHeight: 44).disabled(!enabled(a))
        }
    }

    private func act(_ a: StageAction) {
        if a == .whySlow || a == .whatCanIDo { sheet = a } else { onAction(a) }
    }

    // MARK: VoiceOver

    /// What makes a new announcement: a change of STATE (and who it is with),
    /// never muting, the speaker or a timer flipping inside a call (the mute
    /// button says its own). In chat the slow line is said once when it
    /// appears, and a failed Try now again.
    private var announceKey: String {
        view.stage.isCall
            ? "\(view.stage.wire)|\(view.headline)"
            : "\(view.stage.wire)|\(view.slow)|\(view.retried)|\(view.headline)"
    }

    /// Said politely once a state has lasted a second.
    private func announce() async {
        guard UIAccessibility.isVoiceOverRunning else { return }
        try? await Task.sleep(for: .milliseconds(stageAnnounceAfterMs))
        guard !Task.isCancelled else { return }
        let now = Int64(Date().timeIntervalSince1970 * 1000)
        let fresh = StageAnnouncer.shared.shouldSay("\(view.stage.wire)|\(view.slow)|\(view.headline)", now: now)
        // The 30 s quiet is for chat's connecting and waiting; a call, and a
        // "Try now" that failed again, are said again.
        guard fresh || view.stage.isCall || view.retried > 0 else { return }
        AccessibilityNotification.Announcement(view.spoken).post()
    }
}

/// The two short sheets: why it is slow, and what to do.
private struct StageExplainSheet: View {
    let action: StageAction
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        let why = action == .whySlow
        VStack(alignment: .leading, spacing: 12) {
            Text(why ? StageStrings.whySlow : StageStrings.whatCanIDo)
                .font(.title3.weight(.semibold))
                .accessibilityAddTraits(.isHeader)
            Text(why ? StageStrings.whySlowBody : StageStrings.whatCanIDoBody)
                .font(.body)
                .foregroundStyle(Color.fgMuted)
                .fixedSize(horizontal: false, vertical: true)
            Button(StageStrings.close) { dismiss() }
                .buttonStyle(.bordered)
                .frame(minHeight: 44)
            Spacer(minLength: 0)
        }
        .padding(20)
        .frame(maxWidth: .infinity, alignment: .leading)
        .presentationDetents([.medium, .large])
    }
}

/// Buttons side by side, wrapping onto the next line.
struct StageFlow: Layout {
    var spacing: CGFloat = 8
    var centred = true

    private func rows(_ proposal: ProposedViewSize, _ subviews: Subviews) -> [[Int]] {
        let width = proposal.width ?? .infinity
        var rows: [[Int]] = [[]]
        var used: CGFloat = 0
        for (i, s) in subviews.enumerated() {
            let w = s.sizeThatFits(.unspecified).width
            if used > 0 && used + spacing + w > width {
                rows.append([])
                used = 0
            }
            rows[rows.count - 1].append(i)
            used += (used > 0 ? spacing : 0) + w
        }
        return rows
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        var height: CGFloat = 0
        var widest: CGFloat = 0
        for row in rows(proposal, subviews) {
            let sizes = row.map { subviews[$0].sizeThatFits(.unspecified) }
            height += (sizes.map(\.height).max() ?? 0) + (height > 0 ? spacing : 0)
            widest = max(widest, sizes.map(\.width).reduce(0, +) + CGFloat(max(0, sizes.count - 1)) * spacing)
        }
        return CGSize(width: proposal.width ?? widest, height: height)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var y = bounds.minY
        for row in rows(proposal, subviews) {
            let sizes = row.map { subviews[$0].sizeThatFits(.unspecified) }
            let total = sizes.map(\.width).reduce(0, +) + CGFloat(max(0, sizes.count - 1)) * spacing
            var x = centred ? bounds.minX + max(0, (bounds.width - total) / 2) : bounds.minX
            let h = sizes.map(\.height).max() ?? 0
            for (j, i) in row.enumerated() {
                subviews[i].place(at: CGPoint(x: x, y: y + (h - sizes[j].height) / 2), proposal: ProposedViewSize(sizes[j]))
                x += sizes[j].width + spacing
            }
            y += h + spacing
        }
    }
}
