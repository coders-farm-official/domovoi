import DomovoiKit
import SwiftUI

/// Settings → Chat & AI → Chat: "Chat from away" for this phone (1.5.0).
///
/// The offer already-paired phones get (core-0070). It is set up at home
/// only: the house refuses an enrolment from off the home network
/// (`lan_only`). At home, off is the house's DELETE and the keys wiped here;
/// away (this phone's own settings show the card while it is on), off is
/// `away.leave` over the Noise channel, and the keys go once the house has
/// removed the phone.
struct AwayChatSettingsCard: View {

    let model: ShellModel

    private var away: AwayModel { model.away }

    @ViewBuilder private var lineText: some View {
        if let line = away.shownLine {
            Text(line)
                .font(.footnote)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(AwayStrings.settingsTitle)
                .font(.headline)
                .fixedSize(horizontal: false, vertical: true)
            Text(away.enrolled ? AwayStrings.settingsOn : AwayStrings.offer)
                .font(.footnote)
                .foregroundStyle(Color.fgMuted)
                .fixedSize(horizontal: false, vertical: true)
            if away.controller.readyBy != nil {
                // The house's countdown (core-0107), a second at a time.
                TimelineView(.periodic(from: .now, by: 1)) { _ in lineText }
            } else {
                lineText
            }
            // The DAC2 state, one line or none (never "future-proof" for a
            // connection that didn't use DAC2).
            if let line = away.futureProofLine {
                Text(line)
                    .font(.footnote)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if away.busy {
                HStack(spacing: 8) {
                    ProgressView()
                    Text(away.enrolled ? AwayStrings.turningOff : AwayStrings.settingUp).font(.footnote)
                }
            } else if away.enrolled {
                if away.maybeLapsed {
                    // An unsigned "not enrolled": the keys were kept, and the
                    // person decides (R7F-IOS-ID-1).
                    Button(AwayStrings.setUpAgain) { Task { await away.setUpAgainHere() } }
                        .frame(minHeight: 44)
                }
                Button(AwayStrings.turnOff) { Task { await away.turnOff() } }
                    .frame(minHeight: 44)
            } else {
                // "Try again" after the house enrolled keys that weren't
                // this phone's and was asked to drop them (R7-TOR-1).
                Button(away.retryOffered ? AwayStrings.tryAgain : AwayStrings.turnOn) { Task { await away.turnOn() } }
                    .frame(minHeight: 44)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(RoundedRectangle(cornerRadius: 12).fill(Color.fgMuted.opacity(0.06)))
        // The house's word on it, every time the card is looked at, and
        // every 10 s while its onion is getting ready (restarted when the
        // state moves, e.g. right after turning it on).
        .task(id: away.status?.state) { await away.followStatus() }
    }
}
