import Foundation

// ===========================================================================
// Where each part of a scene is, `t` ms into its loop (1.6.2), as Android's
// `StageScenes.kt`. Pure, so the motion is tested without a screen. A scene
// canvas is 240 x 126 units (ground line, a small house on the right, the
// cat); the app's `StageArtView` draws it, with the who-cat's way of drawing
// (path data, grouped parts, a pure pose function: ``WhoCatMotion``).
// ===========================================================================

public struct StagePose: Equatable, Sendable {
    /// The walking cat's way along the path, in canvas units.
    public var walk = 0.0
    public var walkAlpha = 1.0
    /// The legs' swing in degrees (the two pairs swing opposite ways).
    public var legs = 0.0
    public var head = 0.0
    public var earLeft = 0.0
    public var earRight = 0.0
    /// 1: open eyes.
    public var eyes = 1.0
    public var tail = 0.0
    public var lantern = 1.0
    /// Alpha of the window's glow (never stays lit while getting ready).
    public var glow = 0.0
    /// Alpha of the light on the path from the open door.
    public var light = 0.0
    /// 1: shut.
    public var door = 1.0
    /// Each "z" from 0 (at the chimney) to 1 (gone); below 0: not there.
    public var zOne = -1.0
    public var zTwo = -1.0
    public var puff = -1.0
    public var breathe = 1.0
    public var bell = 0.0
    public var arcs = 0.0
    /// The dot's way along the string, 0 to 1.
    public var dot = 0.5
    /// The string's ripple, in canvas units.
    public var ripple = 0.0

    public init() {}
}

public enum StageMotion {
    /// Frames are drawn at most this often (30 a second).
    public static let frameMs: Int64 = 33
    /// A loop rests on its still frame after this long in the same state.
    public static let restAfterMs: Int64 = 60_000
    /// The one-off "ready" scene's length.
    public static let readyMs: Int64 = 1_400
    public static let sceneWidth = 240.0
    public static let sceneHeight = 126.0

    /// The loop's length, or 0 for a scene that doesn't move.
    public static func periodMs(_ scene: StageScene) -> Int64 {
        switch scene {
        case .connecting: return 6_000
        case .gettingReady: return 3_000
        case .ready: return readyMs
        case .waiting, .restarting: return 4_000
        case .cantReach: return 10_000
        case .ringing: return 2_000
        case .asking: return 1_500
        case .callConnecting: return 1_800
        case .inCall: return 4_000
        case .noPath, .cantCall: return 4_000
        case .off, .ended: return 0
        }
    }

    /// Played once, then held.
    public static func once(_ scene: StageScene) -> Bool {
        scene == .ready || scene == .noPath || scene == .cantCall
    }

    /// How long to draw frames for: a one-off's length, or until a loop rests.
    public static func drawMs(_ scene: StageScene) -> Int64 {
        periodMs(scene) == 0 ? 0 : (once(scene) ? periodMs(scene) : restAfterMs)
    }

    /// The frame for reduced motion, a paused or a resting scene.
    public static func still(_ scene: StageScene) -> StagePose {
        var p = StagePose()
        switch scene {
        case .connecting: p.walk = 34
        case .gettingReady: p.glow = 0.35
        case .ready: p.walk = 52; p.door = 0.18; p.light = 0.55
        case .restarting: p.zOne = 0.4
        case .ringing: p.bell = 16; p.arcs = 1
        case .asking: p.arcs = 1
        case .inCall: p.eyes = 0.5
        default: break
        }
        return p
    }

    /// The pose `t` ms after the scene began.
    public static func pose(_ scene: StageScene, _ t: Int64) -> StagePose {
        let period = periodMs(scene)
        if period == 0 || t < 0 { return still(scene) }
        if once(scene) && t >= period { return still(scene) }
        let p = t % period
        var o = StagePose()
        switch scene {
        case .connecting: return connecting(p)
        case .gettingReady:
            o.lantern = keyed(p, [0, 300, 420, 600, 2_550, 3_000], [0.2, 1, 0.5, 1, 1, 0.2])
            o.glow = keyed(p, [900, 1_650, 2_700], [0, 0.5, 0])
            o.head = keyed(p, [1_800, 2_040, 2_400, 3_000], [0, -7, -7, 0])
            o.tail = keyed(p, [0, 750, 1_500, 2_250, 3_000], [0, -10, 0, 7, 0])
        case .ready:
            o.light = keyed(p, [300, 500], [0, 0.55])
            o.door = keyed(p, [500, 800], [1, 0.18])
            o.walk = keyed(p, [700, 1_400], [0, 52])
            o.legs = (700...1_399).contains(p) ? swing(p - 700) : 0
            o.tail = keyed(p, [0, 700, 1_050, 1_400], [0, 0, -10, 0])
        case .waiting:
            o.tail = keyed(p, [2_200, 2_600, 3_200, 4_000], [0, -10, 7, 0])
            o.eyes = keyed(p, [1_000, 1_100, 1_200], [1, 0.1, 1])
        case .restarting:
            o.zOne = Double(p) / 4_000
            o.zTwo = Double((p + 2_400) % 4_000) / 4_000
            o.puff = p < 1_600 ? Double(p) / 1_600 : -1
            o.breathe = keyed(p, [0, 2_000, 4_000], [1, 1.06, 1])
        case .cantReach:
            o.head = keyed(p, [6_000, 6_600, 7_800, 8_400], [0, -7, -7, 0])
            o.eyes = keyed(p, [8_600, 8_720, 8_840], [1, 0.1, 1])
        case .ringing:
            let burst = p < 1_000
            let sw = keyed(p, [0, 160, 320, 480, 640, 800, 1_000], [0, 18, -18, 18, -18, 8, 0])
            o.bell = sw
            o.arcs = burst ? 1 : 0
            o.earLeft = burst ? -sw / 1.5 : 0
            o.earRight = burst ? sw / 1.5 : 0
            o.tail = keyed(p, [0, 500, 1_000, 1_500, 2_000], [0, -10, 7, -5, 0])
        case .asking:
            o.arcs = keyed(p, [0, 150, 700, 900], [0, 1, 1, 0])
        case .callConnecting:
            o.dot = Double(p) / 1_800
        case .inCall:
            o.eyes = 0.5
            o.ripple = keyed(p, [3_200, 3_400, 3_600, 3_800, 4_000], [0, -2, 2, -1, 0])
        case .noPath:
            o.head = keyed(p, [800, 1_100, 1_900, 2_300], [0, -9, -9, 0])
        case .cantCall:
            o.tail = keyed(p, [600, 1_100, 1_900, 2_600], [0, -10, 7, 0])
        case .off, .ended:
            return still(scene)
        }
        return o
    }

    /// Walks a third of the way, stops and looks, walks to the middle, sits.
    /// It never reaches the door.
    private static func connecting(_ p: Int64) -> StagePose {
        let walking = p < 2_400 || (3_200...4_999).contains(p)
        var o = StagePose()
        o.walk = keyed(p, [0, 2_400, 3_200, 5_000, 6_000], [0, 32, 32, 62, 62])
        o.walkAlpha = keyed(p, [0, 350, 5_700, 6_000], [0, 1, 1, 0])
        o.legs = walking ? swing(p) : 0
        o.earLeft = keyed(p, [2_500, 2_600, 2_700, 2_800], [0, -12, 7, 0])
        o.earRight = keyed(p, [2_800, 2_900, 3_000, 3_100], [0, -12, 7, 0])
        o.eyes = keyed(p, [5_350, 5_450, 5_550], [1, 0.1, 1])
        return o
    }

    private static func swing(_ t: Int64) -> Double { sin(Double(t) / 600 * 2 * .pi) * 22 }

    /// Linear between keyframes (`at` ms, `v` values), held at the ends.
    static func keyed(_ t: Int64, _ at: [Int64], _ v: [Double]) -> Double {
        if t <= at[0] { return v[0] }
        if t >= at[at.count - 1] { return v[v.count - 1] }
        let i = at.lastIndex { $0 <= t } ?? 0
        let f = Double(t - at[i]) / Double(at[i + 1] - at[i])
        return v[i] + (v[i + 1] - v[i]) * f
    }
}

// MARK: - path data

/// One drawing command of an SVG path, in absolute coordinates.
public enum StagePathCommand: Equatable, Sendable {
    case move(Double, Double)
    case line(Double, Double)
    case quad(cx: Double, cy: Double, x: Double, y: Double)
    case cubic(c1x: Double, c1y: Double, c2x: Double, c2y: Double, x: Double, y: Double)
    case close
}

/// The path words the scenes use: M L H V C Q Z and their relative forms.
/// (The who-cat's reader only knows absolute M, L and C.)
public enum StagePathData {

    public static func parse(_ d: String) -> [StagePathCommand] {
        var tokens: [String] = []
        var number = ""
        func flush() { if !number.isEmpty { tokens.append(number); number = "" } }
        for ch in d {
            if ch.isLetter {
                flush()
                tokens.append(String(ch))
            } else if ch == " " || ch == "," {
                flush()
            } else if ch == "-" {
                flush()
                number.append(ch)
            } else {
                number.append(ch)
            }
        }
        flush()
        // "v.2": a number may start with a bare ".": read as given by Double.
        var out: [StagePathCommand] = []
        var i = 0
        var cmd: Character = "M"
        var x = 0.0, y = 0.0, startX = 0.0, startY = 0.0
        func num() -> Double? {
            guard i < tokens.count, let n = Double(tokens[i]) else { return nil }
            i += 1
            return n
        }
        while i < tokens.count {
            if let c = tokens[i].first, c.isLetter, tokens[i].count == 1 {
                cmd = c
                i += 1
                if cmd == "Z" || cmd == "z" {
                    out.append(.close)
                    x = startX; y = startY
                }
                continue
            }
            let rel = cmd.isLowercase
            switch cmd {
            case "M", "m":
                guard let a = num(), let b = num() else { return out }
                x = rel ? x + a : a; y = rel ? y + b : b
                startX = x; startY = y
                out.append(.move(x, y))
                cmd = rel ? "l" : "L"
            case "L", "l":
                guard let a = num(), let b = num() else { return out }
                x = rel ? x + a : a; y = rel ? y + b : b
                out.append(.line(x, y))
            case "H", "h":
                guard let a = num() else { return out }
                x = rel ? x + a : a
                out.append(.line(x, y))
            case "V", "v":
                guard let a = num() else { return out }
                y = rel ? y + a : a
                out.append(.line(x, y))
            case "Q", "q":
                guard let a = num(), let b = num(), let c = num(), let e = num() else { return out }
                let cx = rel ? x + a : a, cy = rel ? y + b : b
                let nx = rel ? x + c : c, ny = rel ? y + e : e
                out.append(.quad(cx: cx, cy: cy, x: nx, y: ny))
                x = nx; y = ny
            case "C", "c":
                guard let a = num(), let b = num(), let c = num(), let e = num(), let f = num(), let g = num() else { return out }
                let c1x = rel ? x + a : a, c1y = rel ? y + b : b
                let c2x = rel ? x + c : c, c2y = rel ? y + e : e
                let nx = rel ? x + f : f, ny = rel ? y + g : g
                out.append(.cubic(c1x: c1x, c1y: c1y, c2x: c2x, c2y: c2y, x: nx, y: ny))
                x = nx; y = ny
            default:
                return out
            }
        }
        return out
    }
}
