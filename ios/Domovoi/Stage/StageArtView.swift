import DomovoiKit
import SwiftUI

/// The house stage's picture (1.6.2): one scene on a 240 by 126 canvas, drawn
/// as the who-cat is (``WhoCatView``): path data, grouped parts, and a pure
/// pose function (``StageMotion``) that says where each part is.
///
/// Decorative: hidden from VoiceOver. It moves only while it is on screen and
/// the app is active and the system's Reduce Motion is off, at most 30 frames
/// a second, and rests on its still frame after 60 s in the same state
/// (``StageMotion/restAfterMs``). No timer or task: a `TimelineView` with a
/// finite schedule, which stops by itself.
struct StageArtView: View {

    let scene: StageScene
    /// False: a still frame (the strip with the keyboard up).
    var animate = true

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.colorScheme) private var scheme
    /// When this picture's loop began; set again each time the app returns.
    @State private var began = Date()

    private var moves: Bool {
        animate && !reduceMotion && scenePhase == .active && StageMotion.drawMs(scene) > 0
    }

    var body: some View {
        Group {
            if moves {
                TimelineView(StageFrames(start: began, lengthMs: StageMotion.drawMs(scene))) { context in
                    let t = Int64(context.date.timeIntervalSince(began) * 1000)
                    canvas(t >= StageMotion.drawMs(scene) ? StageMotion.still(scene) : StageMotion.pose(scene, t))
                }
            } else {
                canvas(StageMotion.still(scene))
            }
        }
        .aspectRatio(StageMotion.sceneWidth / StageMotion.sceneHeight, contentMode: .fit)
        .accessibilityHidden(true)
        .onChange(of: scene) { _, _ in began = Date() }
        .onChange(of: scenePhase) { _, phase in if phase == .active { began = Date() } }
    }

    private func canvas(_ pose: StagePose) -> some View {
        Canvas { context, size in
            let k = min(size.width / StageMotion.sceneWidth, size.height / StageMotion.sceneHeight)
            var g = context
            g.translateBy(x: (size.width - StageMotion.sceneWidth * k) / 2, y: (size.height - StageMotion.sceneHeight * k) / 2)
            g.scaleBy(x: k, y: k)
            StageSceneDrawer(ink: Color.fgMuted, paper: Color(uiColor: .systemBackground), accent: Color.brand)
                .draw(g, scene, pose)
        }
    }
}

/// Frames at most 30 a second from `start`, for `lengthMs`, then one last
/// entry (the still frame), then nothing: the view stops redrawing.
struct StageFrames: TimelineSchedule {
    let start: Date
    let lengthMs: Int64

    struct Entries: Sequence, IteratorProtocol {
        var upcoming: Date?
        let end: Date
        let step: TimeInterval

        mutating func next() -> Date? {
            guard let now = upcoming else { return nil }
            let after = now.addingTimeInterval(step)
            self.upcoming = now >= end ? nil : Swift.min(after, end)
            return now
        }
    }

    func entries(from startDate: Date, mode: TimelineScheduleMode) -> Entries {
        let end = start.addingTimeInterval(Double(lengthMs) / 1000)
        return Entries(upcoming: max(startDate, start), end: end, step: Double(StageMotion.frameMs) / 1000)
    }
}

/// Parsed path data, once per string.
final class StagePathCache: @unchecked Sendable {
    static let shared = StagePathCache()
    private let lock = NSLock()
    private var parsed: [String: Path] = [:]

    func path(_ d: String) -> Path {
        lock.lock(); defer { lock.unlock() }
        if let p = parsed[d] { return p }
        var p = Path()
        for c in StagePathData.parse(d) {
            switch c {
            case .move(let x, let y): p.move(to: CGPoint(x: x, y: y))
            case .line(let x, let y): p.addLine(to: CGPoint(x: x, y: y))
            case .quad(let cx, let cy, let x, let y): p.addQuadCurve(to: CGPoint(x: x, y: y), control: CGPoint(x: cx, y: cy))
            case .cubic(let a, let b, let c2, let e, let x, let y):
                p.addCurve(to: CGPoint(x: x, y: y), control1: CGPoint(x: a, y: b), control2: CGPoint(x: c2, y: e))
            case .close: p.closeSubpath()
            }
        }
        parsed[d] = p
        return p
    }
}

/// The scenes, part by part (Android's `StageArt.kt`, `SceneDraw`).
struct StageSceneDrawer {
    let ink: Color
    let paper: Color
    let accent: Color

    private let pen = StrokeStyle(lineWidth: 1.6, lineCap: .round, lineJoin: .round)

    private func path(_ d: String) -> Path { StagePathCache.shared.path(d) }

    private func line(_ g: GraphicsContext, _ d: String, _ alpha: Double = 1) {
        g.stroke(path(d), with: .color(ink.opacity(alpha)), style: pen)
    }

    /// Filled with the background, then outlined: hides what is behind.
    private func solid(_ g: GraphicsContext, _ d: String, _ alpha: Double = 1) {
        g.fill(path(d), with: .color(paper.opacity(alpha)))
        line(g, d, alpha)
    }

    private func rotated(_ g: GraphicsContext, _ deg: Double, _ px: Double, _ py: Double, _ body: (GraphicsContext) -> Void) {
        var g2 = g
        g2.translateBy(x: px, y: py)
        g2.rotate(by: .degrees(deg))
        g2.translateBy(x: -px, y: -py)
        body(g2)
    }

    private func moved(_ g: GraphicsContext, _ x: Double, _ y: Double, _ body: (GraphicsContext) -> Void) {
        var g2 = g
        g2.translateBy(x: x, y: y)
        body(g2)
    }

    private func scaled(_ g: GraphicsContext, _ sx: Double, _ sy: Double, _ px: Double, _ py: Double, _ body: (GraphicsContext) -> Void) {
        var g2 = g
        g2.translateBy(x: px, y: py)
        g2.scaleBy(x: sx, y: sy)
        g2.translateBy(x: -px, y: -py)
        body(g2)
    }

    private func circle(_ g: GraphicsContext, _ cx: Double, _ cy: Double, _ r: Double, color: Color, alpha: Double = 1, stroke: Bool) {
        let p = Path(ellipseIn: CGRect(x: cx - r, y: cy - r, width: 2 * r, height: 2 * r))
        if stroke { g.stroke(p, with: .color(color.opacity(alpha)), style: pen) } else { g.fill(p, with: .color(color.opacity(alpha))) }
    }

    private func head(_ g: GraphicsContext, _ x: Double, _ y: Double, _ p: StagePose, _ a: Double = 1) {
        moved(g, x - 32, y - 30) { g in
            rotated(g, p.head, 32, 38) { g in
                solid(g, "M18.5 38 C18.5 27 24 22 32 22 C40 22 45.5 27 45.5 38 C40 43 24 43 18.5 38Z", a)
                rotated(g, p.earLeft, 25.5, 28.5) { line($0, "M20.5 28.5 L19.5 16.5 L27 22.8 M21.4 20.6 L22.6 23.2", a) }
                rotated(g, p.earRight, 38.5, 28.5) { line($0, "M43.5 28.5 L44.5 16.5 L37 22.8 M42.6 20.6 L41.4 23.2", a) }
                scaled(g, 1, p.eyes, 32, 30.5) { g in
                    for cx in [26.0, 38.0] {
                        circle(g, cx, 30.5, 2.8, color: ink, alpha: a, stroke: true)
                        circle(g, cx + 0.8, 29.8, 1.2, color: ink, alpha: a, stroke: false)
                    }
                }
                line(g, "M31 34.8 L32 35.8 L33 34.8 M32 35.8 L32 36.8", a)
                line(g, "M23 35.6 L16.5 34.6 M23 37 L17 37.6 M41 35.6 L47.5 34.6 M41 37 L47 37.6", a)
            }
        }
    }

    private func sit(_ g: GraphicsContext, _ x: Double, _ p: StagePose) {
        moved(g, x, 0) { g in
            rotated(g, p.tail, 10, 108) { line($0, "M10 108 C24 112 28 100 22 93 C19 90 15 93 18 96") }
            solid(g, "M-9 90 C-16 98 -16 110 -11 112 L11 112 C16 110 16 98 9 90Z")
            line(g, "M-4 112 L-4 102 M4 112 L4 102")
            head(g, 0, 80, p)
        }
    }

    private func walker(_ g: GraphicsContext, _ x: Double, _ p: StagePose, _ a: Double) {
        moved(g, x + p.walk, 0) { g in
            rotated(g, p.tail, -22, 98) { line($0, "M-22 98 C-32 92 -32 80 -26 76", a) }
            rotated(g, p.legs, -16, 102) { line($0, "M-16 102 L-16 112", a) }
            rotated(g, -p.legs, -9, 103) { line($0, "M-9 103 L-9 112", a) }
            rotated(g, p.legs, 5, 103) { line($0, "M5 103 L5 112", a) }
            rotated(g, -p.legs, 12, 102) { line($0, "M12 102 L12 112", a) }
            solid(g, "M-22 99 C-22 90 14 88 17 97 C16 107 -20 108 -22 99Z", a)
            head(g, 14, 85, p, a)
        }
    }

    private func house(_ g: GraphicsContext, _ p: StagePose, lit: Bool = false, open: Bool = false) {
        solid(g, "M168 112 L168 68 L228 68 L228 112")
        line(g, "M160 72 L198 40 L236 72")
        line(g, "M216 55 L216 44 L225 44 L225 62")
        let glow = lit ? 1 : p.glow
        if glow > 0 { g.fill(Path(CGRect(x: 208, y: 78, width: 13, height: 13)), with: .color(accent.opacity(glow))) }
        line(g, "M208 78 h13 v13 h-13z M214.5 78 v13")
        if open {
            g.fill(path("M178 112 V84 H196 V112 L190 122 H156Z"), with: .color(accent.opacity(p.light)))
            scaled(g, p.door, 1, 178, 84) { g in
                let door = Path(CGRect(x: 178, y: 84, width: 18, height: 28))
                g.fill(door, with: .color(paper))
                g.stroke(door, with: .color(ink), style: pen)
            }
        } else {
            g.stroke(Path(CGRect(x: 178, y: 84, width: 18, height: 28)), with: .color(ink), style: pen)
            circle(g, 192, 99, 1.5, color: ink, stroke: false)
        }
    }

    private func ground(_ g: GraphicsContext) { line(g, "M4 112 L236 112") }

    private func trail(_ g: GraphicsContext) {
        var p = Path()
        p.move(to: CGPoint(x: 20, y: 120))
        p.addLine(to: CGPoint(x: 180, y: 118))
        g.stroke(p, with: .color(ink), style: StrokeStyle(lineWidth: 3, lineCap: .round, dash: [1, 8]))
    }

    private func phoneString(_ g: GraphicsContext, _ d: String) {
        solid(g, "M65 90 h10 v12 h-10z")
        line(g, "M65 94 h10 M65 98 h10")
        line(g, d)
    }

    private func z(_ g: GraphicsContext, _ at: Double, _ d: String) {
        guard at >= 0 else { return }
        let alpha = at < 0.3 ? at / 0.3 : (1 - at) / 0.7
        moved(g, 10 * at, 6 - 22 * at) { line($0, d, min(max(alpha, 0), 1)) }
    }

    func draw(_ g: GraphicsContext, _ scene: StageScene, _ p: StagePose) {
        switch scene {
        case .connecting:
            ground(g); trail(g); house(g, p); walker(g, 34, p, p.walkAlpha)
        case .gettingReady:
            ground(g); house(g, p)
            line(g, "M160 112 V90")
            g.fill(Path(CGRect(x: 156, y: 82, width: 8, height: 9)), with: .color(accent.opacity(p.lantern)))
            line(g, "M155 82 h10 l-5 -5z M156 91 h8")
            sit(g, 108, p)
        case .ready:
            ground(g); trail(g); house(g, p, lit: p.light > 0, open: true)
            walker(g, 122, p, 1)
        case .waiting:
            ground(g); trail(g); house(g, p); sit(g, 84, p)
            solid(g, "M106 98 h24 v14 h-24z")
            line(g, "M106 98 l12 8 l12 -8")
        case .restarting:
            ground(g); house(g, p)
            z(g, p.zOne, "M222 38 h7 l-7 7 h7")
            z(g, p.zTwo, "M234 30 h5 l-5 5 h5")
            if p.puff >= 0 {
                circle(g, 220.5, 40 - p.puff * 22, 3 + p.puff * 3, color: ink, alpha: 1 - p.puff, stroke: true)
            }
            scaled(g, 1, p.breathe, 130, 112) { g in
                solid(g, "M108 112 C104 90 150 88 152 112Z")
                line(g, "M112 112 C128 104 144 104 156 110")
            }
            head(g, 122, 100, p)
        case .cantReach:
            line(g, "M4 112 H112 L116 120 M148 122 L152 112 H236")
            var small = g
            small.translateBy(x: 70, y: 39)
            small.scaleBy(x: 0.65, y: 0.65)
            house(small, p)
            sit(g, 72, p)
        case .off:
            ground(g); house(g, p)
            line(g, "M187 84 L182 92 M187 84 L192 92")
            circle(g, 187, 99, 8, color: paper, stroke: false)
            circle(g, 187, 99, 8, color: ink, stroke: true)
            line(g, "M182 99 H192")
            sit(g, 130, p)
        case .ringing:
            ground(g); house(g, p, lit: true)
            rotated(g, p.bell, 198, 12) { g in
                solid(g, "M188 26 C188 8 208 8 208 26 L212 30 H184Z")
                circle(g, 198, 33, 3, color: accent, stroke: false)
            }
            line(g, "M178 12 C173 18 173 26 178 32 M218 12 C223 18 223 26 218 32", p.arcs)
            sit(g, 90, p)
        case .asking:
            ground(g); house(g, p, lit: true); phoneString(g, "M75 96 Q140 102 208 86")
            line(g, "M226 74 C232 80 232 90 226 96 M234 70 C242 80 242 92 234 100", p.arcs)
            sit(g, 42, p)
        case .callConnecting:
            ground(g); house(g, p); phoneString(g, "M75 96 Q132 128 208 86")
            let t = p.dot
            let x = 82 + 104 * t
            let y = t < 0.5 ? 100 + 20 * t : 110 - 32 * (t - 0.5)
            circle(g, x, y, 4, color: accent, stroke: false)
            sit(g, 42, p)
        case .inCall:
            ground(g); house(g, p, lit: true)
            moved(g, 0, p.ripple) { phoneString($0, "M75 96 L208 86") }
            sit(g, 42, p)
        case .noPath:
            ground(g); house(g, p)
            phoneString(g, "M75 96 C100 104 112 100 118 110 M116 108 l-4 5 M118 110 l4 4")
            sit(g, 42, p)
        case .cantCall, .ended:
            ground(g); house(g, p); sit(g, 128, p)
        }
    }
}
