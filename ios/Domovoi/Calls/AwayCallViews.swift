import DomovoiKit
import SwiftUI

/// Calls from away (1.6.0, C2/C3) on the away screen: the rooms this phone
/// can call, each with a Call button. Where calling isn't on offer
/// (``AwayCallsModel/unavailable``) the buttons are drawn disabled and the
/// card says why in one line, never just absent: a control that can't work
/// must say so.
struct AwayCallRoomsCard: View {

    let calls: AwayCallsModel

    var body: some View {
        let why = calls.unavailable
        let busy = calls.call.map { !$0.isOver } ?? false
        VStack(alignment: .leading, spacing: 6) {
            Text(AwayCallStrings.callARoom)
                .font(.subheadline.weight(.semibold))
                .accessibilityAddTraits(.isHeader)
            if let why {
                Text(why.words)
                    .font(.footnote)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if calls.rooms.isEmpty && why == nil {
                Text(AwayCallStrings.noRoomsYet)
                    .font(.footnote)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            ForEach(calls.rooms) { room in
                HStack(spacing: 12) {
                    Text(verbatim: room.label)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 0)
                    Button {
                        Task { await calls.dial(room) }
                    } label: {
                        Label(AwayCallStrings.call, systemImage: "phone.fill")
                    }
                    .buttonStyle(BrandFillButtonStyle())
                    .frame(minHeight: 44)
                    .disabled(busy || why != nil)
                    .accessibilityLabel(AwayCallStrings.callRoom(room.label))
                    .accessibilityHint(why?.words ?? "")
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 16)
        .padding(.vertical, 8)
    }
}

/// The in-call screen for a call from away: the room's name, where the call
/// is, "Future-proof" only when the house said so, and mute, speaker and
/// hang up. A ring the system's call screen didn't take rings here, with
/// Answer and Decline: a person's taps, the only way the app answers.
struct AwayCallScreen: View {

    let calls: AwayCallsModel

    var body: some View {
        if let call = calls.call {
            VStack(spacing: 20) {
                Spacer(minLength: 24)
                Image(systemName: "house.fill")
                    .font(.system(size: 44))
                    .foregroundStyle(Color.brandInk)
                    .accessibilityHidden(true)
                Text(verbatim: call.label)
                    .font(.largeTitle.weight(.semibold))
                    .multilineTextAlignment(.center)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityAddTraits(.isHeader)
                Text(verbatim: AwayCallStrings.phaseLine(call))
                    .font(.body)
                    .multilineTextAlignment(.center)
                    .fixedSize(horizontal: false, vertical: true)
                if case .ended = call.phase, let tryLine = call.endNotice?.tryLine {
                    Text(verbatim: tryLine)
                        .font(.subheadline)
                        .foregroundStyle(Color.fgMuted)
                        .multilineTextAlignment(.center)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if case .live = call.phase {
                    Text(Duration.seconds(calls.elapsedSec).formatted(.time(pattern: .minuteSecond)))
                        .font(.title3.monospacedDigit())
                        .foregroundStyle(Color.fgMuted)
                }
                if let label = call.futureProofLabel {
                    Label(label, systemImage: "lock.shield")
                        .font(.footnote.weight(.semibold))
                        .padding(.horizontal, 12)
                        .padding(.vertical, 6)
                        .background(Capsule().strokeBorder(Color.fgMuted.opacity(0.4)))
                }
                Spacer(minLength: 24)
                controls(call)
                    .padding(.bottom, 24)
            }
            .padding(.horizontal, 24)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(Color(uiColor: .systemBackground).ignoresSafeArea())
        }
    }

    @ViewBuilder private func controls(_ call: AwayCall) -> some View {
        switch call.phase {
        case .ringing:
            HStack(spacing: 16) {
                Button(CallsStrings.decline, role: .destructive) { calls.decline() }
                    .buttonStyle(DangerFillButtonStyle())
                    .frame(minHeight: 44)
                Button(CallsStrings.answer) { Task { await calls.answer() } }
                    .buttonStyle(BrandFillButtonStyle())
                    .frame(minHeight: 44)
            }
        case .ended:
            VStack(spacing: 12) {
                // The honest fallback: a message, where the message path is.
                if let action = call.endNotice?.action {
                    Button(action.title) { calls.requestMessage() }
                        .buttonStyle(BrandFillButtonStyle())
                        .frame(minHeight: 44)
                }
                Button("OK") { calls.dismiss() }
                    .buttonStyle(.bordered)
                    .frame(minHeight: 44)
            }
        default:
            VStack(spacing: 16) {
                HStack(spacing: 16) {
                    Toggle(isOn: Binding(get: { calls.muted }, set: { calls.setMuted($0) })) {
                        Label(CallsStrings.mute, systemImage: calls.muted ? "mic.slash.fill" : "mic.fill")
                    }
                    .toggleStyle(.button)
                    .frame(minHeight: 44)
                    Toggle(isOn: Binding(get: { calls.speakerOn }, set: { calls.setSpeaker($0) })) {
                        Label(AwayCallStrings.speaker, systemImage: calls.speakerOn ? "speaker.wave.3.fill" : "speaker.fill")
                    }
                    .toggleStyle(.button)
                    .frame(minHeight: 44)
                }
                Button(CallsStrings.hangUp, role: .destructive) { calls.hangUp() }
                    .buttonStyle(DangerFillButtonStyle())
                    .frame(minHeight: 44)
            }
        }
    }
}

/// What the app tells away calling, and away chat's engine about calls:
/// away or home, on screen or not, the link, the house's signed status and
/// its rooms (read at home, remembered for away).
struct AwayCallsLifecycle: ViewModifier {

    let shell: ShellModel
    let calls: AwayCallsModel
    @Environment(\.scenePhase) private var scenePhase

    private var shows: Bool {
        guard let call = calls.call else { return false }
        return call.phase != .ringing || call.ringsInApp
    }

    func body(content: Content) -> some View {
        content
            .fullScreenCover(isPresented: Binding(
                get: { shows },
                set: { up in if !up, calls.call?.isOver == true { calls.dismiss() } }
            )) {
                AwayCallScreen(calls: calls)
            }
            .onChange(of: scenePhase, initial: true) { _, _ in sync() }
            .onChange(of: shell.screen, initial: true) { _, screen in
                sync()
                // At home: remember the rooms and the house's word for away.
                // Only in a build that can carry a call (nothing is read
                // otherwise).
                guard AwayCallGate.phoneCarriesAudio, !awayIsAway(screen) else { return }
                let client = shell.container.client
                Task {
                    let doc = try? await client.getUntracked(RoomsApi.houseRooms, as: HouseRoomsDoc.self)
                    calls.noteRooms(doc)
                }
            }
            .onChange(of: shell.away.status) { _, status in calls.noteStatus(status) }
            .onChange(of: shell.away.controller.linkEpoch) { _, _ in
                calls.linkChanged(shell.away.controller.callLink)
                sync()
            }
            .onChange(of: calls.holdsLink) { _, _ in sync() }
            .onChange(of: calls.ringWhenAway) { _, _ in sync() }
    }

    private func sync() {
        calls.update(away: awayIsAway(shell.screen) && shell.away.enrolled, active: scenePhase != .background)
        shell.away.controller.callsWanted = calls.wantsLink
        shell.away.controller.callInProgress = calls.holdsLink
        calls.linkChanged(shell.away.controller.callLink)
    }
}
