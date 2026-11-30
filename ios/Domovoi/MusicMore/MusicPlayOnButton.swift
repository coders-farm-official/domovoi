import DomovoiKit
import SwiftUI

/// "Play on…" — the labelled cast control on every full player surface
/// (1.5.0, core-0087/0088): Music's player tab and the mini player's sheet,
/// which are the same ``MusicPlayerTabView``.
///
/// It reads "Play on…", or "Playing on <room>" while the phone's queue plays
/// in a room, and opens "this phone" then the rooms, the current one ticked.
/// Absent when it could do nothing (``MusicPlayOn/menu(castingTo:rooms:refusal:)``):
/// no room to offer and nothing cast. A queue no room can play keeps the
/// button, with the rooms greyed and the reason said (Android's
/// `PlayOnButton`).
struct MusicPlayOnButton: View {

    let player: MusicLocalQueueModel
    let rooms: [String]

    static let identifier = "music.playOn"

    var body: some View {
        if let menu = MusicPlayOn.menu(
            castingTo: player.castingTo,
            rooms: rooms,
            refusal: MusicCastPlanner.refusal(player.castPlan())
        ) {
            Menu {
                Button {
                    guard menu.isCasting else { return }
                    Task { @MainActor in
                        guard let engine = player.engine else { return }
                        _ = await engine.playHere()
                    }
                } label: {
                    if menu.isCasting {
                        Text(MusicPlayOnStrings.thisPhone)
                    } else {
                        Label(MusicPlayOnStrings.thisPhone, systemImage: "checkmark")
                    }
                }
                if let refusal = menu.refusal {
                    Text(refusal)
                }
                ForEach(menu.rooms, id: \.self) { room in
                    Button {
                        guard room != menu.castingTo else { return }
                        player.cast(to: room)
                    } label: {
                        if room == menu.castingTo {
                            Label(room, systemImage: "checkmark")
                        } else {
                            Text(room)
                        }
                    }
                    .disabled(menu.refusal != nil)
                }
            } label: {
                HStack(spacing: 8) {
                    Image(systemName: menu.isCasting ? "hifispeaker.fill" : "airplayaudio")
                        .accessibilityHidden(true)
                    Text(menu.label)
                        .font(.subheadline.weight(.semibold))
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.horizontal, 14)
                .frame(minHeight: 44)
                .contentShape(Capsule())
                .background(
                    menu.isCasting ? Color.brand.opacity(0.15) : Color(.secondarySystemBackground),
                    in: Capsule()
                )
            }
            .buttonStyle(.plain)
            .foregroundStyle(Color.brandInk)
            .accessibilityLabel(menu.label)
            .accessibilityHint(MusicPlayOnStrings.hint)
            .accessibilityIdentifier(Self.identifier)
        }
    }
}
