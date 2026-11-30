import DomovoiKit
import SwiftUI

/// The curious cat on "Who's using this phone?": `web/static/img/who-cat.svg`
/// (viewBox 0 0 64 48, line art in the current colour), drawn natively so
/// each of its groups (head with ear-left, ear-right and eyes; tail) moves on
/// its own: a head tilt, an ear twitch, a blink and a tail sway, once when it
/// appears and now and then after (6 to 15 s apart, at random), never a
/// constant loop. Still when Reduce Motion is on (``WhoCatMotion``).
/// Decorative: hidden from VoiceOver. Tinted with the theme's muted ink.
struct WhoCatView: View {

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    @State private var head: Double = 0
    @State private var earLeft: Double = 0
    @State private var earRight: Double = 0
    @State private var eyes: Double = 1
    @State private var tail: Double = 0

    /// The svg's size on the card (the web's 72 by 54).
    private let width: CGFloat = 72
    private let height: CGFloat = 54

    var body: some View {
        let motion = WhoCatMotion(reduceMotion: reduceMotion)
        ZStack {
            // The head, turned -12° about (32, 39) as the svg's outer group.
            ZStack {
                layer(WhoCatShape(paths: WhoCatPaths.head))
                layer(WhoCatShape(paths: WhoCatPaths.earLeft))
                    .rotationEffect(.degrees(earLeft), anchor: unit(25.5, 28.5))
                layer(WhoCatShape(paths: WhoCatPaths.earRight))
                    .rotationEffect(.degrees(earRight), anchor: unit(38.5, 28.5))
                ZStack {
                    layer(WhoCatShape(paths: WhoCatPaths.eyes))
                    WhoCatShape(paths: [], dots: WhoCatPaths.pupils).fill(.foreground)
                }
                .scaleEffect(x: 1, y: eyes, anchor: unit(32, 30.5))
                layer(WhoCatShape(paths: WhoCatPaths.face))
            }
            .rotationEffect(.degrees(head), anchor: unit(32, 38))
            .rotationEffect(.degrees(-12), anchor: unit(32, 39))
            layer(WhoCatShape(paths: WhoCatPaths.ground))
            layer(WhoCatShape(paths: WhoCatPaths.tail))
                .rotationEffect(.degrees(tail), anchor: unit(50.6, 40))
        }
        .frame(width: width, height: height)
        .foregroundStyle(Color.fgMuted)
        .accessibilityHidden(true)
        // Once on appear, then now and then; cancelled with the view, and
        // never started under Reduce Motion.
        .task(id: motion.animates) {
            guard motion.animates else { return still() }
            var first = true
            while !Task.isCancelled {
                if !first {
                    let gap = WhoCatMotion.nextGap(Double.random(in: 0..<1))
                    try? await Task.sleep(for: .seconds(gap))
                    if Task.isCancelled { return }
                }
                for move in WhoCatMotion.round(first: first, pick: Double.random(in: 0..<1)) {
                    await play(move)
                    if Task.isCancelled { return }
                }
                first = false
            }
        }
    }

    private func still() {
        head = 0
        earLeft = 0
        earRight = 0
        eyes = 1
        tail = 0
    }

    private func unit(_ x: Double, _ y: Double) -> UnitPoint {
        UnitPoint(x: x / 64, y: y / 48)
    }

    private func layer(_ shape: WhoCatShape) -> some View {
        shape.stroke(.foreground, style: StrokeStyle(lineWidth: 1.6 * width / 64, lineCap: .round, lineJoin: .round))
    }

    /// One move, keyed as the svg's keyframes.
    private func play(_ move: WhoCatMotion.Move) async {
        switch move {
        case .tilt:
            await step(0.35) { head = -7 }
            try? await Task.sleep(for: .milliseconds(400))
            await step(0.35) { head = 0 }
        case .twitchLeft:
            await step(0.12) { earLeft = -12 }
            await step(0.12) { earLeft = 6 }
            await step(0.12) { earLeft = 0 }
        case .twitchRight:
            await step(0.12) { earRight = 12 }
            await step(0.12) { earRight = -6 }
            await step(0.12) { earRight = 0 }
        case .blink:
            await step(0.1) { eyes = 0.1 }
            await step(0.1) { eyes = 1 }
        case .sway:
            await step(0.3) { tail = -10 }
            await step(0.35) { tail = 6 }
            await step(0.3) { tail = 0 }
        }
    }

    private func step(_ seconds: Double, _ change: () -> Void) async {
        withAnimation(.easeInOut(duration: seconds)) { change() }
        try? await Task.sleep(for: .seconds(seconds))
    }
}

/// One group of the svg, in its own 64 by 48 coordinates, scaled to the frame.
struct WhoCatShape: Shape {
    let paths: [String]
    var dots: [(x: Double, y: Double, r: Double)] = []
    var circles: [(x: Double, y: Double, r: Double)] = []

    func path(in rect: CGRect) -> Path {
        var p = Path()
        for d in paths { WhoCatPaths.add(d, to: &p) }
        for c in circles + dots {
            p.addEllipse(in: CGRect(x: c.x - c.r, y: c.y - c.r, width: c.r * 2, height: c.r * 2))
        }
        return p.applying(CGAffineTransform(scaleX: rect.width / 64, y: rect.height / 48))
    }
}

/// The svg's path data, group by group (web/static/img/who-cat.svg).
enum WhoCatPaths {
    static let head = ["M18.5 38 C18.5 27 24 22 32 22 C40 22 45.5 27 45.5 38"]
    static let earLeft = ["M20.5 28.5 L19.5 16.5 L27 22.8 M21.4 20.6 L22.6 23.2"]
    static let earRight = ["M43.5 28.5 L44.5 16.5 L37 22.8 M42.6 20.6 L41.4 23.2"]
    /// The eyes' rings as paths (two circles of r 2.8).
    static let eyes = [circle(26, 30.5, 2.8), circle(38, 30.5, 2.8)]
    static let pupils: [(x: Double, y: Double, r: Double)] = [(26.8, 29.8, 1.2), (38.8, 29.8, 1.2)]
    static let face = [
        "M31 34.8 L32 35.8 L33 34.8 M32 35.8 L32 36.8",
        "M23 35.6 L16.5 34.6 M23 37 L17 37.6 M41 35.6 L47.5 34.6 M41 37 L47 37.6",
    ]
    static let ground = [
        "M4 40 L60 40",
        "M19.5 40 C19.5 37.4 24.5 37.4 24.5 40 M21.2 38.6 L21.2 40 M22.8 38.6 L22.8 40",
        "M39.5 40 C39.5 37.4 44.5 37.4 44.5 40 M41.2 38.6 L41.2 40 M42.8 38.6 L42.8 40",
    ]
    static let tail = ["M51 40 C55.5 38.5 57 33.5 54 30.5 C52.5 29 50.5 30 51.5 31.5"]

    /// A circle as four cubic arcs, in the svg's own path words.
    static func circle(_ cx: Double, _ cy: Double, _ r: Double) -> String {
        let k = r * 0.5523
        return "M\(cx + r) \(cy) "
            + "C\(cx + r) \(cy + k) \(cx + k) \(cy + r) \(cx) \(cy + r) "
            + "C\(cx - k) \(cy + r) \(cx - r) \(cy + k) \(cx - r) \(cy) "
            + "C\(cx - r) \(cy - k) \(cx - k) \(cy - r) \(cx) \(cy - r) "
            + "C\(cx + k) \(cy - r) \(cx + r) \(cy - k) \(cx + r) \(cy)"
    }

    /// The absolute M, L and C commands the svg uses.
    static func add(_ d: String, to path: inout Path) {
        var tokens: [String] = []
        var number = ""
        for ch in d {
            if ch == "M" || ch == "L" || ch == "C" {
                if !number.isEmpty { tokens.append(number); number = "" }
                tokens.append(String(ch))
            } else if ch == " " || ch == "," {
                if !number.isEmpty { tokens.append(number); number = "" }
            } else {
                number.append(ch)
            }
        }
        if !number.isEmpty { tokens.append(number) }
        var i = 0
        var command = "M"
        func next() -> CGFloat { defer { i += 1 }; return CGFloat(Double(tokens[i]) ?? 0) }
        while i < tokens.count {
            if ["M", "L", "C"].contains(tokens[i]) {
                command = tokens[i]
                i += 1
                continue
            }
            switch command {
            case "M":
                guard i + 1 < tokens.count else { return }
                path.move(to: CGPoint(x: next(), y: next()))
            case "L":
                guard i + 1 < tokens.count else { return }
                path.addLine(to: CGPoint(x: next(), y: next()))
            default:
                guard i + 5 < tokens.count else { return }
                let c1 = CGPoint(x: next(), y: next())
                let c2 = CGPoint(x: next(), y: next())
                path.addCurve(to: CGPoint(x: next(), y: next()), control1: c1, control2: c2)
            }
        }
    }
}
