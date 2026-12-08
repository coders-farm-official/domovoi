import DomovoiKit
import SwiftUI

/// Home's Guest Wi-Fi card (1.6.0): for the household only, folded behind
/// "Show the card" as the dashboard's Home has it; nothing when the house
/// has no card set up (``GuestWifiModel``). An admin sets it on the
/// dashboard (Settings → Guest Wi-Fi links there).
struct HomeGuestWifiView: View {

    let card: GuestWifiCard?
    @State private var open = false

    var body: some View {
        if let card {
            HomeCard(
                title: GuestWifiStrings.title,
                actionLabel: open ? GuestWifiStrings.hide : GuestWifiStrings.show,
                onAction: { open.toggle() }
            ) {
                if open {
                    GuestWifiCardView(card: card)
                }
            }
        }
    }
}
