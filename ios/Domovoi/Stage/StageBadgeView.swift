import DomovoiKit
import SwiftUI

extension StageTone {
    /// The tone's ink, dark enough (light) or light enough (dark) to keep the
    /// words' contrast. Never the only sign of the state: the badge has its
    /// own shape and word.
    var ink: Color {
        switch self {
        case .ok: return Color.okInk
        case .wait: return Color.warnInk
        case .bad: return Color.errInk
        case .neutral: return Color.fgMuted
        }
    }
}

/// A badge's shape on a 16 by 16 grid, as the mockup's icons.
struct StageBadgeShape: View {
    let badge: StageBadge
    let color: Color
    var size: CGFloat = 14

    private static func data(_ badge: StageBadge) -> String {
        switch badge {
        case .check: return "M4.5 8.2 L7 10.7 L11.5 5.8"
        case .pause: return "M5.5 3 V13 M10.5 3 V13"
        case .warn: return "M8 2 L15 14 H1Z M8 6.5 V9.5 M8 11.8 v.2"
        case .no: return "M3.5 3.5 L12.5 12.5"
        case .bell: return "M4 11 V7 C4 4.8 5.8 3 8 3 C10.2 3 12 4.8 12 7 v4 l1.5 1.5 h-11z M7 14.5 h2"
        case .info: return "M8 7.5 V11.5 M8 4.8 v.2"
        case .spin, .stop: return "M0 0"
        }
    }

    var body: some View {
        Canvas { context, canvasSize in
            var g = context
            let k = min(canvasSize.width, canvasSize.height) / 16
            g.scaleBy(x: k, y: k)
            let pen = StrokeStyle(lineWidth: 1.7, lineCap: .round, lineJoin: .round)
            func ring(_ r: CGFloat) {
                g.stroke(Path(ellipseIn: CGRect(x: 8 - r, y: 8 - r, width: 2 * r, height: 2 * r)), with: .color(color), style: pen)
            }
            switch badge {
            case .spin:
                g.stroke(Path(ellipseIn: CGRect(x: 2, y: 2, width: 12, height: 12)), with: .color(color),
                         style: StrokeStyle(lineWidth: 1.7, lineCap: .round, dash: [4, 3.4]))
            case .check: ring(7)
            case .no, .info: ring(6.5)
            case .stop: g.fill(Path(CGRect(x: 4, y: 4, width: 8, height: 8)), with: .color(color))
            default: break
            }
            g.stroke(StagePathCache.shared.path(Self.data(badge)), with: .color(color), style: pen)
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }
}

/// A badge: its own shape and, when `word` is given, a word, in the tone's ink.
struct StageBadgeChip: View {
    let badge: StageBadge
    let tone: StageTone
    let word: String?

    var body: some View {
        HStack(spacing: 6) {
            StageBadgeShape(badge: badge, color: tone.ink)
            if let word {
                Text(word)
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(tone.ink)
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 3)
        .overlay(Capsule().strokeBorder(tone.ink, lineWidth: 1.5))
    }
}
