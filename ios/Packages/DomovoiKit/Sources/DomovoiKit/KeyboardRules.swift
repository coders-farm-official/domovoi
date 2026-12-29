import CoreGraphics

/// Which keyboards the phone bar and the chat header make room for.
public enum KeyboardRules {

    /// Shorter than this is not a keyboard that takes the screen: a hardware
    /// keyboard's shortcut bar, an inline predictive strip.
    public static let minimumHeight: CGFloat = 120

    /// The height a **docked** software keyboard takes from the window, or 0.
    /// `frame` is the keyboard's end frame and `window` the window's bounds,
    /// both in the window's coordinates. A floating or undocked keyboard (not
    /// nearly the window's width, or not touching its foot) takes none.
    public static func dockedHeight(frame: CGRect, window: CGRect) -> CGFloat {
        guard window.width > 0, frame.width >= window.width * 0.9 else { return 0 }
        guard abs(frame.maxY - window.maxY) < 2 || frame.maxY > window.maxY else { return 0 }
        let shown = frame.intersection(window)
        guard !shown.isNull, shown.height >= minimumHeight else { return 0 }
        return shown.height
    }
}
