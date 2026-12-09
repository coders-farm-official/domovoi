import DomovoiKit
import SwiftUI

/// "Is my house OK?" (1.6.0): the house's one sentence, with its tone, and
/// "details" (Settings → Health). Nothing at all when the house says
/// nothing for this phone (``homeHouseCheckLine(_:shared:)``). A shared
/// screen gets the count only and no link, as the dashboard.
struct HomeHouseCheckView: View {

    let doc: HouseCheckDoc?
    let shared: Bool
    let onDetails: () -> Void

    var body: some View {
        if let line = homeHouseCheckLine(doc, shared: shared) {
            HomeCard(
                title: HomeHouseCheckStrings.title,
                actionLabel: shared ? nil : HomeHouseCheckStrings.details,
                onAction: onDetails
            ) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    ToneDot(tone: line.tone)
                    Text(line.text)
                        .font(.subheadline)
                        .fixedSize(horizontal: false, vertical: true)
                        .multilineTextAlignment(.leading)
                }
                .accessibilityElement(children: .combine)
            }
        }
    }
}
