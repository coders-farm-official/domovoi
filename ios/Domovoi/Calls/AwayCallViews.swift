import DomovoiKit
import SwiftUI

/// Calls from away (1.6.0, C2/C3) on the away screen: the rooms this phone
/// can call, each with a Call button. A phone with no internet gets one
/// muted line instead (``AwayCallsModel/callsNeedInternet``). Otherwise the
/// buttons stay, and a tap that can't call says why (``CallWhy``).
struct AwayCallRoomsCard: View {

    let calls: AwayCallsModel
    /// A tap on Call that can't call says why, on the stage (``CallWhy``).
    @State private var cantCall: String?

    var body: some View {
        if calls.callsNeedInternet {
            Text(AwayCallStrings.needsInternet)
                .font(.footnote)
                .foregroundStyle(Color.fgMuted)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 16)
                .padding(.vertical, 8)
        } else {
            roomsCard
        }
    }

    @ViewBuilder private var roomsCard: some View {
        let why = calls.unavailable
        VStack(alignment: .leading, spacing: 6) {
            Text(AwayCallStrings.callARoom)
                .font(.subheadline.weight(.semibold))
                .accessibilityAddTraits(.isHeader)
            if calls.rooms.isEmpty {
                // No button to tap, so the reason is said here.
                Text(why?.words ?? AwayCallStrings.noRoomsYet)
                    .font(.footnote)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            ForEach(calls.rooms) { room in
                HStack(spacing: 12) {
                    Text(verbatim: room.label)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 0)
                    // Shown while this phone has internet (else the card shows one line
                    // instead); a tap that can't call says why.
                    Button {
                        if let why = calls.whyNotCall { cantCall = why } else { Task { await calls.dial(room) } }
                    } label: {
                        Label(AwayCallStrings.call, systemImage: "phone.fill")
                    }
                    .buttonStyle(BrandFillButtonStyle())
                    .frame(minHeight: 44)
                    .accessibilityLabel(AwayCallStrings.callRoom(room.label))
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 16)
        .padding(.vertical, 8)
        .sheet(isPresented: Binding(get: { cantCall != nil }, set: { if !$0 { cantCall = nil } })) {
            if let why = cantCall { CallWhySheet(why: why) }
        }
    }
}

/// "Can't call yet" and the one reason, on the house stage.
struct CallWhySheet: View {
    let why: String
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(spacing: 12) {
            HouseStageView(view: CallStatusMap.cantCall(why), size: .full, actions: [])
            Button(StageStrings.close) { dismiss() }
                .buttonStyle(.bordered)
                .frame(minHeight: 44)
        }
        .padding(16)
        .presentationDetents([.medium, .large])
    }
}

/// The call screen for a call from away, on the house stage (1.6.2): the
/// picture, the badge, where the call stands, and its buttons. A ring the
/// system's call screen didn't take rings here, with Answer and Decline: a
/// person's taps, the only way the app answers. "Future-proof" shows only when
/// the house said so. A failed call offers **Try again** only for a call this
/// phone placed, and **Send a message** where away chat is.
struct AwayCallScreen: View {

    let calls: AwayCallsModel

    var body: some View {
        if let call = calls.call, var view = CallStatusMap.status(call, muted: calls.muted) {
            let mayRetry = !call.incoming && call.roomID != nil
            let _ = (view.noRetry = !mayRetry)
            VStack(spacing: 12) {
                Spacer(minLength: 12)
                HouseStageView(
                    view: view,
                    size: .full,
                    actions: offered(view, call: call, mayRetry: mayRetry),
                    muted: calls.muted,
                    speaker: calls.speakerOn
                ) { act($0, call: call) }
                if case .live = call.phase {
                    Text(Duration.seconds(calls.elapsedSec).formatted(.time(pattern: .minuteSecond)))
                        .font(.title3.monospacedDigit())
                        .foregroundStyle(Color.fgMuted)
                }
                Spacer(minLength: 12)
            }
            .padding(.horizontal, 24)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(Color(uiColor: .systemBackground).ignoresSafeArea())
        }
    }

    /// The buttons the stage offers, less any that can't change anything.
    private func offered(_ view: StageView, call: AwayCall, mayRetry: Bool) -> [StageAction] {
        view.actions.filter { a in
            switch a {
            case .tryAgain: return mayRetry
            case .sendMessage: return call.endNotice?.action != nil
            default: return true
            }
        }
    }

    private func act(_ a: StageAction, call: AwayCall) {
        switch a {
        case .decline: calls.decline()
        case .answer: Task { await calls.answer() }
        case .mute: calls.setMuted(!calls.muted)
        case .speaker: calls.setSpeaker(!calls.speakerOn)
        case .hangUp: calls.hangUp()
        case .tryAgain:
            if let id = call.roomID { Task { await calls.dial(AwayCallRoom(roomID: id, label: call.label)) } }
        case .sendMessage: calls.requestMessage()
        case .close: calls.dismiss()
        default: break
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
