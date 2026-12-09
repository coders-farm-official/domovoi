import DomovoiKit
import SwiftUI

/// Tools → Recipes (1.6.0): the household's recipes live on the dashboard
/// for now, so this screen says so and opens that page. Cooking itself is
/// in the rooms ("let's cook …"); a room phone shows the step it is on.
struct RecipesView: View {

    let model: ShellModel
    @Environment(\.openURL) private var openURL

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(RecipesStrings.title)
                        .font(.title2.weight(.semibold))
                        .accessibilityAddTraits(.isHeader)
                    Text(RecipesStrings.sub)
                        .font(.subheadline)
                        .foregroundStyle(Color.fgMuted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Text(RecipesStrings.onDashboard)
                    .font(.subheadline)
                    .fixedSize(horizontal: false, vertical: true)
                if let url = DashboardPage.url(serverURL: model.inputs.serverURL, page: "recipes").flatMap(URL.init(string:)) {
                    Button {
                        openURL(url)
                    } label: {
                        Label(RecipesStrings.open, systemImage: "arrow.up.forward.square")
                            .font(.subheadline.weight(.semibold))
                            .padding(.horizontal, 12)
                            .frame(minHeight: 44)
                            .contentShape(Capsule())
                    }
                    .buttonStyle(InkOutlineButtonStyle(ink: Color.brandInk))
                } else {
                    Text(RecipesStrings.noServer)
                        .font(.subheadline)
                        .foregroundStyle(Color.fgMuted)
                }
            }
            .padding(16)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}
