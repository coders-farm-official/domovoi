import DomovoiKit
import SwiftUI

/// The call on the app's own screen: a ring the system's call screen didn't
/// take, an answered call (mute, hang up), and how it ended. Answer and
/// Decline here are a person's taps, the only way the app answers.
struct CallsCallCard: View {

    let calls: CallsModel

    var body: some View {
        if let call = calls.call, call.phase != .ringing || call.ringsInApp {
            VStack(alignment: .leading, spacing: 10) {
                Text(verbatim: title(call))
                    .font(.headline)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityAddTraits(.isHeader)
                if case .live = call.phase {
                    Text(Duration.seconds(calls.elapsedSec).formatted(.time(pattern: .minuteSecond)))
                        .font(.footnote.monospacedDigit())
                        .foregroundStyle(Color.fgMuted)
                }
                if case .live = call.phase, let note = calls.peerMicNote {
                    Text(verbatim: note)
                        .font(.footnote)
                        .foregroundStyle(Color.fgMuted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                HStack(spacing: 12) { controls(call) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(16)
            .background(RoundedRectangle(cornerRadius: 16).fill(.regularMaterial))
            .padding(.horizontal, 16)
            .padding(.bottom, 8)
            .accessibilityElement(children: .contain)
        }
    }

    private func title(_ call: CallsCall) -> String {
        switch call.phase {
        case .ringing: return CallsStrings.incoming(call.ring.from.label)
        case .answering, .connecting: return CallsStrings.connectingCall
        case .live: return CallsStrings.live(call.ring.from.label)
        case .ended(let sentence): return sentence
        }
    }

    @ViewBuilder private func controls(_ call: CallsCall) -> some View {
        switch call.phase {
        case .ringing:
            Button(CallsStrings.decline, role: .destructive) { calls.decline() }
                .buttonStyle(.bordered)
                .frame(minHeight: 44)
            Button(CallsStrings.answer) { Task { await calls.answer() } }
                .buttonStyle(BrandFillButtonStyle())
                .frame(minHeight: 44)
        case .answering, .connecting, .live:
            if case .live = call.phase {
                Button(calls.muted ? CallsStrings.unmute : CallsStrings.mute) { calls.setMuted(!calls.muted) }
                    .buttonStyle(.bordered)
                    .frame(minHeight: 44)
            }
            Button(CallsStrings.hangUp, role: .destructive) { calls.hangUp() }
                .buttonStyle(DangerFillButtonStyle())
                .frame(minHeight: 44)
        case .ended:
            Button("OK") { calls.dismiss() }
                .buttonStyle(.bordered)
                .frame(minHeight: 44)
        }
    }
}

/// Settings → Household → Phones & browsers: "Calls" for this phone and its
/// person (1.6.0, C1). "Ring this phone at home" registers the ring key; the
/// person's own "Rooms can ring me" and "Don't ring me" are the dashboard's.
struct CallsSettingsCard: View {

    let model: ShellModel
    @Environment(CallsModel.self) private var calls: CallsModel?
    @Environment(AwayCallsModel.self) private var awayCalls: AwayCallsModel?

    var body: some View {
        if let calls, model.isPaired,
           !DeviceRegistry.isSharedScreen(answer: model.sharedScreenAnswer, paired: model.isPaired) {
            card(calls)
        }
    }

    private func card(_ calls: CallsModel) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(CallsStrings.title)
                .font(.headline)
            Toggle(isOn: Binding(
                get: { calls.ringsHere },
                set: { on in Task { if on { await calls.turnOn() } else { await calls.turnOff() } } }
            )) {
                Text(CallsStrings.ringHere)
            }
            .disabled(calls.settingUp)
            .frame(minHeight: 44)
            Text(CallsStrings.ringHereNote)
                .font(.footnote)
                .foregroundStyle(Color.fgMuted)
                .fixedSize(horizontal: false, vertical: true)
            if calls.settingUp {
                HStack(spacing: 8) { ProgressView(); Text(CallsStrings.turningOn).font(.footnote) }
            }
            if let awayCalls, awayCalls.offersRingWhenAway {
                Toggle(isOn: Binding(
                    get: { awayCalls.ringWhenAway },
                    set: { awayCalls.setRingWhenAway($0) }
                )) {
                    Text(AwayCallStrings.ringWhenAway)
                }
                .frame(minHeight: 44)
                Text(AwayCallStrings.ringWhenAwayNote)
                    .font(.footnote)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let line = calls.setupLine {
                Text(verbatim: line).font(.footnote).fixedSize(horizontal: false, vertical: true)
            } else if calls.ringsHere, let line = calls.line.sentence {
                Text(verbatim: line).font(.footnote).fixedSize(horizontal: false, vertical: true)
            }
            if let mine = calls.mine {
                Divider()
                Text(verbatim: CallsStrings.status(mine, until: Self.local(mine.doNotRingUntil)))
                    .font(.footnote)
                    .fixedSize(horizontal: false, vertical: true)
                Toggle(isOn: Binding(
                    get: { mine.roomsCanRing },
                    set: { on in Task { await calls.change(.roomsCanRing(on)) } }
                )) { Text(CallsStrings.roomsCanRing) }
                .frame(minHeight: 44)
                Picker(CallsStrings.doNotRing, selection: Binding<CallsDoNotRing?>(
                    get: { Self.choice(mine) },
                    set: { choice in
                        guard let choice else { return }
                        Task { await calls.change(.doNotRing(choice)) }
                    }
                )) {
                    // A timed one reads back as on-until-a-time: shown as it
                    // is, never as a choice it wasn't (the dashboard's "On, …").
                    if Self.choice(mine) == nil {
                        Text(verbatim: "On, until \(Self.local(mine.doNotRingUntil) ?? "later")").tag(CallsDoNotRing?.none)
                    }
                    ForEach(CallsDoNotRing.allCases, id: \.self) { Text($0.label).tag(Optional($0)) }
                }
                .frame(minHeight: 44)
                Text(CallsStrings.phonesThatRing).font(.subheadline.weight(.semibold))
                if mine.phones.isEmpty {
                    Text(CallsStrings.noPhoneYet).font(.footnote).foregroundStyle(Color.fgMuted)
                }
                ForEach(mine.phones) { phone in
                    Text(verbatim: (phone.name ?? "a phone") + (phone.canRing ? "" : " · can’t ring: \(CallsStrings.whyNot(phone.whyNot))"))
                        .font(.footnote)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            if let line = calls.mineLine {
                Text(verbatim: line).font(.footnote).foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(RoundedRectangle(cornerRadius: 12).fill(Color.fgMuted.opacity(0.06)))
        .task(id: model.container.client.baseURL) { await calls.refreshMine() }
    }

    /// "Don't ring me" as the picker shows it: off, until turned back on, or
    /// nil for one that ends at a time.
    private static func choice(_ mine: CallsMine) -> CallsDoNotRing? {
        guard mine.doNotRing else { return .off }
        return mine.doNotRingUntilTurnedOff ? .untilOff : nil
    }

    private static func local(_ iso: String?) -> String? {
        guard let iso else { return nil }
        let plain = ISO8601DateFormatter()
        let fractional = ISO8601DateFormatter()
        fractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        guard let date = plain.date(from: iso) ?? fractional.date(from: iso) else { return nil }
        return date.formatted(date: .abbreviated, time: .shortened)
    }
}
