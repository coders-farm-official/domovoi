import DomovoiKit
import SwiftUI

/// Home's "On this day" card (1.6.0, Photos organizing): photos from this
/// day in earlier years, six of each, only when an admin turned on "Show
/// 'On this day' on Home" (`GET /api/photos/settings`, off by default), and
/// only for the household: never an unpaired phone (a guest) and never a
/// shared screen (``PhotosOrganizeRules/memoriesOnHome(_:paired:shared:)``).
/// Nothing on Home when the day has none. A photo, or "see in Photos",
/// opens Photos.
struct HomeMemoriesView: View {
    let memories: PhotoMemoriesModel
    let thumbs: PhotoThumbStore
    let onOpenPhotos: () -> Void

    var body: some View {
        if !memories.groups.isEmpty {
            PhotoMemoriesStrip(memories: memories, thumbs: thumbs, onOpen: { _ in onOpenPhotos() }, onSeePhotos: onOpenPhotos)
                .padding(16)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color(.secondarySystemBackground), in: RoundedRectangle(cornerRadius: 12))
        }
    }
}
