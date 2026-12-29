import DomovoiKit
import SwiftUI
import UIKit

/// How tall the docked on-screen keyboard is right now (0 when it is down, or
/// when it is floating, undocked or only a shortcut bar), from UIKit's own
/// notifications and the window's own bounds (``KeyboardRules``). Android's
/// `keyboardUp()` / `BottomChrome` (`AppShell.kt:688`, `:714`) is the model:
/// the bottom chrome goes while the keyboard is up, because the keyboard
/// needs that space.
extension View {

    /// Writes the keyboard's height into `height` as it comes and goes.
    func keyboardHeight(_ height: Binding<CGFloat>) -> some View {
        onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillChangeFrameNotification)) { note in
            let screenFrame = (note.userInfo?[UIResponder.keyboardFrameEndUserInfoKey] as? CGRect) ?? .zero
            let window = UIApplication.shared.connectedScenes
                .compactMap { $0 as? UIWindowScene }
                .flatMap(\.windows)
                .first { $0.isKeyWindow }
            guard let window else { height.wrappedValue = 0; return }
            // The frame is in screen coordinates; the window's are its own.
            let frame = window.screen.coordinateSpace.convert(screenFrame, to: window.coordinateSpace)
            height.wrappedValue = KeyboardRules.dockedHeight(frame: frame, window: window.bounds)
        }
        .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillHideNotification)) { _ in
            height.wrappedValue = 0
        }
    }
}
