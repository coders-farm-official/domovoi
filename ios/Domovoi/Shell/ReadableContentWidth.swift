import DomovoiKit
import SwiftUI

/// Holds list and form content to ``ReadableWidth/points``, centred, on an
/// iPad at regular width. Everywhere else (an iPhone in any orientation, an
/// iPad in a narrow Split View) it returns the content untouched.
///
/// The rule lives in `DomovoiKit` (``ReadableWidth/maxWidth(idiom:width:)``)
/// so it is tested; this only reads the environment and applies it.
struct ReadableContentWidth: ViewModifier {

    @Environment(\.horizontalSizeClass) private var sizeClass

    func body(content: Content) -> some View {
        if let cap = ReadableWidth.maxWidth(idiom: .current, width: ShellWidth(sizeClass)) {
            content
                .frame(maxWidth: cap)
                .frame(maxWidth: .infinity)
        } else {
            content
        }
    }
}

extension View {

    /// See ``ReadableContentWidth``. Use it once, at the top of a screen.
    func readableContentWidth() -> some View {
        modifier(ReadableContentWidth())
    }

    /// ``readableContentWidth()`` when `applies` is true, else the view as is.
    @ViewBuilder func readableContentWidth(if applies: Bool) -> some View {
        if applies { readableContentWidth() } else { self }
    }
}
