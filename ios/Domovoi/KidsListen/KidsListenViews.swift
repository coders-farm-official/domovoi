import DomovoiKit
import SwiftUI

/// Kids' room listen-in on this phone (1.6.0, docs/API_REFERENCE.md §3.13c):
/// the "Listen in" card on Rooms, the listening screen, the banner above
/// every screen while it runs, and the listen log. Every decision is
/// ``KidsListenModel``'s; these only draw it.
///
/// The indicator: this app has no Live Activity and no widget extension, so
/// while a listen-in runs a red banner sits above every screen of the app
/// (``KidsListenBanner``), and with the app in the background iOS's own
/// microphone indicator shows (the audio session stays `.playAndRecord`
/// under the `audio` background mode, as the drop-in's does).
enum KidsListenHost {

    /// The model with the phone's real parts: the drop-in's audio engine and
    /// audio session, the microphone prompt and Face ID / the passcode.
    @MainActor
    static func make(shell: ShellModel) -> KidsListenModel {
        KidsListenModel(
            client: shell.container.client,
            admin: shell.container.admin,
            transport: URLSessionDropInTransport(),
            audio: DropInAudioEngine(),
            session: AVAudioSessionControl(),
            permission: AVAudioMicPermission(),
            ownerCheck: DeviceOwnerCheck(),
            phoneID: { shell.deviceID }
        )
    }
}

// MARK: - the card on Rooms

/// "Listen in": one row per kids' room this phone may listen to, and the
/// listen log for adults. Drawn only when there is something to show.
struct KidsListenCard: View {

    let listen: KidsListenModel

    @Environment(\.scenePhase) private var scenePhase

    private var showsLog: Bool { listen.logLoaded && !listen.logHidden && !listen.log.isEmpty }

    var body: some View {
        Group {
            if !listen.rooms.isEmpty || showsLog {
                PanelCard(title: KidsListenStrings.listenIn, sub: KidsListenStrings.listIntro) {
                    ForEach(listen.rooms) { room in
                        row(room)
                    }
                    if let note = listen.listNote {
                        Text(note)
                            .font(.footnote)
                            .foregroundStyle(Color.warnInk)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if showsLog {
                        NavigationLink {
                            KidsListenLogView(listen: listen)
                        } label: {
                            Label(KidsListenStrings.logTitle, systemImage: "list.bullet.rectangle")
                                .font(.subheadline)
                        }
                    }
                }
            } else {
                Color.clear.frame(height: 0)
            }
        }
        .task {
            await listen.refresh()
            await listen.loadLog()
        }
        .onChange(of: scenePhase) { _, phase in
            guard phase == .active else { return }
            Task {
                await listen.refresh()
                await listen.loadLog()
            }
        }
    }

    private func row(_ room: KidsRoom) -> some View {
        HStack(alignment: .center, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text(verbatim: room.name)
                    .font(.body)
                    .fixedSize(horizontal: false, vertical: true)
                if !room.allowed {
                    Text(KidsListenStrings.refusal(room.code ?? "not_allowed"))
                        .font(.footnote)
                        .foregroundStyle(Color.warnInk)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 8)
            Button {
                listen.presented = true
                Task { await listen.start(room) }
            } label: {
                Label(KidsListenStrings.listenIn, systemImage: "ear")
                    .font(.subheadline)
            }
            .buttonStyle(InkOutlineButtonStyle())
            .disabled(!room.allowed || listen.state.isBusy)
            .accessibilityLabel("\(KidsListenStrings.listenIn), \(room.name)")
        }
    }
}

// MARK: - the banner over every screen

/// Red, above every screen of the app, for as long as this phone is listening
/// (or about to). A tap opens the listening screen; End ends it.
struct KidsListenBanner: View {

    let listen: KidsListenModel

    var body: some View {
        TimelineView(.periodic(from: .now, by: 1)) { context in
            let line = KidsListenStrings.banner(
                listen.room?.name ?? "",
                secondsLeft: listen.state.isLive ? listen.secondsLeft(at: context.date) : nil
            )
            HStack(spacing: 10) {
                Button {
                    listen.presented = true
                } label: {
                    HStack(spacing: 8) {
                        Image(systemName: "ear.fill")
                            .accessibilityHidden(true)
                        Text(listen.state.isLive ? line : KidsListenStrings.connecting)
                            .font(.subheadline.weight(.semibold).monospacedDigit())
                            .fixedSize(horizontal: false, vertical: true)
                            .multilineTextAlignment(.leading)
                        Spacer(minLength: 0)
                    }
                    .contentShape(.rect)
                }
                .buttonStyle(.plain)
                .accessibilityLabel(listen.state.isLive ? line : KidsListenStrings.connecting)
                .accessibilityHint("Opens the listening screen")
                Button(KidsListenStrings.end) { listen.end() }
                    .font(.subheadline.weight(.semibold))
                    .padding(.horizontal, 12)
                    .frame(minHeight: 44)
                    .overlay(Capsule().strokeBorder(Color.dangerFg.opacity(0.7), lineWidth: 1))
                    .buttonStyle(.plain)
            }
            .foregroundStyle(Color.dangerFg)
            .padding(.horizontal, 14)
            .padding(.vertical, 6)
            .frame(maxWidth: .infinity)
            .background(Color.danger)
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("kids-listen-banner")
        }
    }
}

// MARK: - the listening screen

struct KidsListenScreen: View {

    let listen: KidsListenModel

    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        ScrollView {
            VStack(spacing: 14) {
                Text(KidsListenStrings.listeningTo(listen.room?.name ?? ""))
                    .font(.title2)
                    .multilineTextAlignment(.center)
                    .accessibilityAddTraits(.isHeader)
                    .fixedSize(horizontal: false, vertical: true)
                status
                if listen.state.isLive {
                    if listen.expiring {
                        Text(KidsListenStrings.expiring)
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(Color.warnInk)
                            .multilineTextAlignment(.center)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if let note = listen.renewNote {
                        Text(note)
                            .font(.subheadline)
                            .foregroundStyle(Color.errInk)
                            .multilineTextAlignment(.center)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                controls
                if listen.state.isLive {
                    Text(listen.talkBackMuted ? KidsListenStrings.talkBackOff : KidsListenStrings.talkBackOn)
                        .font(.footnote)
                        .foregroundStyle(Color.fgMuted)
                        .multilineTextAlignment(.center)
                        .fixedSize(horizontal: false, vertical: true)
                }
                VStack(spacing: 6) {
                    if let chime = listen.chime {
                        Text(KidsListenStrings.chimeLine(chime))
                    }
                    Text(KidsListenStrings.thirtyMinutes)
                    Text(KidsListenStrings.roomSees)
                }
                .font(.caption)
                .foregroundStyle(Color.fgMuted)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
            }
            .padding(24)
            .frame(maxWidth: .infinity)
        }
        .scrollBounceBehavior(.basedOnSize)
        .presentationDetents(typeSize.isAccessibilitySize ? [.large] : [.medium, .large])
    }

    @ViewBuilder
    private var status: some View {
        switch listen.state {
        case .idle, .confirming, .connecting:
            HomeTonePill(label: KidsListenStrings.connecting, tone: .idle)
        case .live:
            TimelineView(.periodic(from: .now, by: 1)) { context in
                HStack(spacing: 8) {
                    ToneDot(tone: .err, live: true)
                    Text(listen.secondsLeft(at: context.date).map(KidsListenStrings.timeLeft) ?? KidsListenStrings.connecting)
                        .font(.title3.monospacedDigit())
                        .fixedSize(horizontal: false, vertical: true)
                }
                .accessibilityElement(children: .combine)
            }
        case .ended(let note):
            Text(note)
                .font(.subheadline)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
        case .failed(let note):
            Text(note)
                .font(.subheadline)
                .foregroundStyle(Color.errInk)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    @ViewBuilder
    private var controls: some View {
        let stack = typeSize.isAccessibilitySize ? AnyLayout(VStackLayout(spacing: 12)) : AnyLayout(HStackLayout(spacing: 12))
        stack {
            if listen.state.isLive {
                Button {
                    listen.setTalkBackMuted(!listen.talkBackMuted)
                } label: {
                    Label(
                        listen.talkBackMuted ? KidsListenStrings.talkBack : KidsListenStrings.muteTalkBack,
                        systemImage: listen.talkBackMuted ? "mic.slash" : "mic"
                    )
                    .font(.subheadline)
                }
                .buttonStyle(InkOutlineButtonStyle())
                Button {
                    listen.renew()
                } label: {
                    Label(listen.renewing ? KidsListenStrings.renewing : KidsListenStrings.renew,
                          systemImage: "arrow.clockwise")
                        .font(.subheadline.weight(listen.expiring ? .semibold : .regular))
                }
                .buttonStyle(InkOutlineButtonStyle())
                .disabled(listen.renewing)
            }
            Button {
                if listen.state.isBusy {
                    listen.end()
                } else {
                    listen.dismiss()
                }
            } label: {
                Label(listen.state.isBusy ? KidsListenStrings.end : KidsListenStrings.close,
                      systemImage: listen.state.isBusy ? "stop.fill" : "xmark")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(Color.dangerFg)
                    .padding(.horizontal, 16)
                    .frame(minHeight: 44)
                    .background(Color.danger, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .contentShape(.rect)
            }
            .buttonStyle(.plain)
        }
    }
}

// MARK: - the listen log

/// Every listen-in, refused try and clearing, newest first. Reached only when
/// the log answered (a 403 hides the link).
struct KidsListenLogView: View {

    let listen: KidsListenModel

    var body: some View {
        List {
            Section {
                Text(KidsListenStrings.logIntro)
                    .font(.footnote)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
                if let note = listen.logNote {
                    Text(note)
                        .font(.footnote)
                        .foregroundStyle(Color.warnInk)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            if !listen.logHidden {
                Section {
                    if listen.log.isEmpty {
                        Text(KidsListenStrings.logEmpty)
                            .font(.subheadline)
                    }
                    ForEach(listen.log) { entry in
                        VStack(alignment: .leading, spacing: 4) {
                            Text(verbatim: KidsListenStrings.logLine(entry))
                                .font(.subheadline.weight(entry.live ? .semibold : .regular))
                                .fixedSize(horizontal: false, vertical: true)
                            if let started = entry.startedAt {
                                times(started, entry.endedAt)
                                    .font(.footnote)
                                    .foregroundStyle(Color.fgMuted)
                            }
                            let detail = KidsListenStrings.logDetail(entry)
                            if !detail.isEmpty {
                                Text(verbatim: detail)
                                    .font(.footnote)
                                    .foregroundStyle(Color.fgMuted)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                        .accessibilityElement(children: .combine)
                    }
                }
            }
        }
        .navigationTitle(KidsListenStrings.logTitle)
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { await listen.loadLog() }
        .task { await listen.loadLog() }
    }

    private func times(_ started: Date, _ ended: Date?) -> Text {
        let from = Text(started, format: .dateTime.weekday(.abbreviated).day().month(.abbreviated).hour().minute())
        guard let ended else { return from }
        return Text("\(from) – \(Text(ended, format: .dateTime.hour().minute()))")
    }
}
