import SwiftUI
import UIKit

/// How tall the on-screen keyboard is right now (0 when it is down), from
/// UIKit's own notifications. Android's `keyboardUp()` / `BottomChrome`
/// (`AppShell.kt:688`, `:714`) is the model: the bottom chrome goes while the
/// keyboard is up, because the keyboard needs that space.
extension View {

    /// Writes the keyboard's height into `height` as it comes and goes.
    func keyboardHeight(_ height: Binding<CGFloat>) -> some View {
        onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillChangeFrameNotification)) { note in
            let frame = (note.userInfo?[UIResponder.keyboardFrameEndUserInfoKey] as? CGRect) ?? .zero
            // Screen coordinates: a keyboard sliding off the bottom has its
            // top at the screen's foot, which is a height of 0.
            height.wrappedValue = max(0, UIScreen.main.bounds.height - frame.minY)
        }
        .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillHideNotification)) { _ in
            height.wrappedValue = 0
        }
    }
}
