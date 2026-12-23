import Foundation

/// How wide list and form content may grow on an iPad.
///
/// On a 13" iPad at regular width the screens (Audiobooks, Settings, Music
/// lists, Files, Home, Friend houses) stretched edge to edge and were mostly
/// empty space. The app caps their content at ``points``, centred, and the
/// app's `readableContentWidth()` modifier asks this type whether to.
///
/// **Only an iPad at regular width is capped.** An iPhone never is, in either
/// orientation (a Pro Max in landscape reports a regular width class, and the
/// phone layout there must not change), and an iPad in a narrow Split View or
/// Slide Over, which is compact, is not either.
public enum ReadableWidth {

    /// The cap, in points: a comfortable line length for lists and forms.
    public static let points: Double = 720

    /// The cap for this device and window, or nil for "no cap".
    public static func maxWidth(idiom: ShellIdiom, width: ShellWidth) -> Double? {
        idiom == .pad && width == .regular ? points : nil
    }
}

extension Route {

    /// Whether this screen's content is held to ``ReadableWidth``.
    ///
    /// Every screen but the two that are a wall of pictures or a picture of
    /// their own: the photo grid and the video library and player stay full
    /// width, where a cap would only waste the display.
    public var usesReadableWidth: Bool {
        switch self {
        case .photos, .videos: return false
        default: return true
        }
    }
}
