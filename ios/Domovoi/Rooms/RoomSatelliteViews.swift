import DomovoiKit
import SwiftUI

// ---------------------------------------------------------------------------
// Satellites live inside their room (1.5.0, owner-approved).
//
// The small pieces every place that shows a room's satellites draws: the
// icon with its shape mark, the room's health label with its own shape, the
// card's row of icons and its accent. The dashboard's twins are
// components.jsx SatelliteHealthIcons and styles.css `.sat-hicon`,
// `.sat-hmark` and `.room-health-label`. Health is the server's
// (domovoi/room_health.py, on `GET /api/rooms`); nothing here works it out,
// and nothing is colour alone: every icon has a shape and its words as its
// accessibility label, and the room's colour comes with a shape and a word.
// ---------------------------------------------------------------------------

/// The mark in a satellite icon's corner (`.sat-hmark`): a filled dot (ok),
/// a triangle (warn), a square (down), a hollow ring (off, or a state this
/// app does not know).
struct SatShapeMark: View {

    let state: SatHealthState

    @ScaledMetric(relativeTo: .caption2) private var size: CGFloat = 7

    var body: some View {
        mark
            .frame(width: size, height: size)
            .accessibilityHidden(true)
    }

    @ViewBuilder
    private var mark: some View {
        switch state.shape {
        case .dot:
            Circle().fill(state.tone.dotColour)
                .overlay { Circle().strokeBorder(Color(.systemBackground), lineWidth: 1) }
        case .triangle:
            SatTriangle().fill(state.tone.dotColour)
        case .square:
            RoundedRectangle(cornerRadius: 1).fill(state.tone.dotColour)
                .overlay { RoundedRectangle(cornerRadius: 1).strokeBorder(Color(.systemBackground), lineWidth: 1) }
        case .ring:
            Circle().fill(Color(.systemBackground))
                .overlay { Circle().strokeBorder(Color.fgMuted, lineWidth: 1.5) }
        }
    }
}

/// The warn mark: a triangle pointing up (`clip-path: polygon(50% 0, 100%
/// 100%, 0 100%)`).
struct SatTriangle: Shape {
    func path(in rect: CGRect) -> Path {
        var p = Path()
        p.move(to: CGPoint(x: rect.midX, y: rect.minY))
        p.addLine(to: CGPoint(x: rect.maxX, y: rect.maxY))
        p.addLine(to: CGPoint(x: rect.minX, y: rect.maxY))
        p.closeSubpath()
        return p
    }
}

/// One satellite's glyph, coloured by its state, with the shape mark in its
/// corner. Decorative: whoever draws it gives the words. A kind with no icon
/// (a screen, or one this app does not know) draws its state's shape alone,
/// as the dashboard's list draws a status dot; room cards leave it out
/// (``RoomSatIcons``).
struct SatHealthGlyph: View {

    let sat: HouseSatellite

    var body: some View {
        let state = sat.state
        if let symbol = satKindSymbol(sat.kind) {
            Image(systemName: symbol)
                .font(.subheadline)
                .foregroundStyle(state.tone.inkColour)
                .padding(.trailing, 3)
                .padding(.bottom, 2)
                .overlay(alignment: .bottomTrailing) { SatShapeMark(state: state) }
                .accessibilityHidden(true)
        } else {
            SatShapeMark(state: state)
        }
    }
}

/// The room's roll-up in words with its own shape (`.room-health-label`):
/// circle-check, triangle-alert, circle-x. Nothing for an empty room.
struct RoomHealthLabel: View {

    let health: RoomHealth

    var body: some View {
        let state = health.roomState
        if state.shown, !health.label.isEmpty {
            HStack(alignment: .firstTextBaseline, spacing: 4) {
                if let symbol = state.symbol {
                    Image(systemName: symbol)
                        .font(.caption)
                        .accessibilityHidden(true)
                }
                Text(health.label)
                    .font(.caption)
                    .fixedSize(horizontal: false, vertical: true)
                    .multilineTextAlignment(.leading)
            }
            .foregroundStyle(state.ink.inkColour)
            .accessibilityElement(children: .combine)
        }
    }
}

/// A room card's row of satellites (`SatelliteHealthIcons`): the room's
/// label at its left, then one icon per satellite (up to four, then "+N"),
/// each a 44-point target that opens the room on that satellite.
struct RoomSatelliteIconsRow: View {

    let room: HouseRoom

    /// A satellite's id: open the room on it. Nil (the "+N"): open the room
    /// on its Satellites tab.
    let onOpen: (String?) -> Void

    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        let icons = RoomSatIcons(room)
        if typeSize.isAccessibilitySize {
            VStack(alignment: .leading, spacing: 4) {
                label
                iconRow(icons)
            }
        } else {
            HStack(alignment: .center, spacing: 8) {
                label
                Spacer(minLength: 4)
                iconRow(icons)
            }
        }
    }

    @ViewBuilder
    private var label: some View {
        if let h = room.health { RoomHealthLabel(health: h) }
    }

    private func iconRow(_ icons: RoomSatIcons) -> some View {
        HStack(spacing: 0) {
            ForEach(icons.shown) { sat in
                Button { onOpen(sat.satelliteID) } label: {
                    SatHealthGlyph(sat: sat)
                        .frame(minWidth: 44, minHeight: 44)
                        .contentShape(.rect)
                }
                .buttonStyle(.plain)
                .accessibilityLabel(satelliteAccessibilityName(sat, roomName: room.name))
            }
            if icons.more > 0 {
                Button { onOpen(nil) } label: {
                    Text("+\(icons.more)")
                        .font(.caption.monospaced())
                        .foregroundStyle(Color.fgMuted)
                        .padding(.horizontal, 6)
                        .frame(minWidth: 44, minHeight: 44)
                        .contentShape(.rect)
                }
                .buttonStyle(.plain)
                .accessibilityLabel(satellitesMoreLabel(icons.more, roomName: room.name))
            }
        }
    }
}

extension View {
    /// The room's accent: a thin edge in its colour on the card's leading
    /// side (`.home-room[data-health]`). Nothing for an empty room or one
    /// with no health; the label beside the icons carries the words.
    func roomHealthAccent(_ health: RoomHealth?) -> some View {
        overlay(alignment: .leading) {
            if let tone = health?.roomState.accent {
                RoundedRectangle(cornerRadius: 1.5)
                    .fill(tone.dotColour)
                    .frame(width: 3)
                    .padding(.vertical, 12)
                    .accessibilityHidden(true)
            }
        }
    }
}

// ---------------------------------------------------------------------------
// The room screen's Satellites tab
// ---------------------------------------------------------------------------

/// The Satellites tab (the dashboard's room drawer, `shown === 'satellites'`):
/// "Upgrade all" for an admin, every satellite with its icon, name, health
/// and version, and one satellite's own controls when it is opened. A
/// satellite in no room yet is drawn straight away, with "Not in a room yet".
struct RoomsSatellitesTabView: View {

    let shell: ShellModel
    let model: RoomsModel

    /// The room, or nil for a satellite in no room yet.
    let room: HouseRoom?

    /// The id the screen was opened with: the room's, or the lone device's.
    let openID: String

    /// A satellite in no room yet.
    let lone: Bool

    private var adminHeld: Bool {
        roomAdminHeld(shell.admin.state, sharedScreen: shell.visibility.sharedScreen)
    }

    var body: some View {
        if let room {
            if let id = model.openSatelliteID, let sat = room.satellites.first(where: { $0.satelliteID == id }) {
                RoomsSatelliteDeviceView(
                    shell: shell, model: model, sat: sat, room: room,
                    onBack: { model.openSatellite(nil) }
                )
            } else {
                list(room)
            }
        } else if !lone, !model.houseRooms.everAnswered {
            // "Has ever answered", never `answered`: that flips false on each
            // refresh while an older core's /api/rooms keeps failing, and the
            // device view below (an open confirm, a config edit) would blank.
            ProgressView()
                .frame(maxWidth: .infinity, alignment: .center)
                .accessibilityLabel(RoomSatelliteWords.tab)
        } else if let sat = model.satellite(openID) {
            // A lone satellite; or a server before 1.5.0, whose rooms read
            // has no such room: the room's own device, as before.
            RoomsSatelliteDeviceView(
                shell: shell, model: model, sat: sat, room: nil, onBack: nil, notInARoom: lone
            )
        } else {
            Text(RoomsStrings.roomIsGone(openID))
                .font(.subheadline)
                .foregroundStyle(Color.fgMuted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func list(_ room: HouseRoom) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            if adminHeld {
                RoomsUpgradeAllView(model: model, room: room)
            }
            if room.satellites.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Text(RoomSatelliteWords.noSatellites)
                        .font(.subheadline)
                        .fixedSize(horizontal: false, vertical: true)
                    Text(RoomSatelliteWords.noSatellitesHint)
                        .font(.footnote)
                        .foregroundStyle(Color.fgMuted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            } else {
                ForEach(room.satellites) { sat in
                    row(sat, room: room)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// One satellite (`RoomSatelliteRow`): icon, name, health, and under it
    /// the board, type and version. The whole row opens it.
    private func row(_ sat: HouseSatellite, room: HouseRoom) -> some View {
        Button {
            model.openSatellite(sat.satelliteID)
        } label: {
            VStack(alignment: .leading, spacing: 4) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    SatHealthGlyph(sat: sat)
                    Text(satelliteDisplayName(sat, roomName: room.name))
                        .font(.subheadline.weight(.semibold))
                        .fixedSize(horizontal: false, vertical: true)
                        .multilineTextAlignment(.leading)
                    Spacer(minLength: 4)
                    Image(systemName: "chevron.right")
                        .font(.caption)
                        .foregroundStyle(Color.fgMuted)
                        .accessibilityHidden(true)
                }
                HStack(spacing: 6) {
                    if sat.speaksForRoom {
                        HomeTonePill(label: RoomSatelliteWords.speaksForRoom, tone: .brand)
                    }
                    SatHealthPill(sat: sat)
                }
                Text(details(sat))
                    .font(.caption)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
                    .multilineTextAlignment(.leading)
                if sat.needsUpdate {
                    Text(sat.isPhone ? RoomSatelliteWords.updateTheApp : RoomSatelliteWords.updateTheSoftware)
                        .font(.caption)
                        .foregroundStyle(Color.warnInk)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .padding(12)
            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            .contentShape(.rect)
            .background(.quaternary.opacity(0.4), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        }
        .buttonStyle(.plain)
        .accessibilityElement(children: .combine)
        .accessibilityLabel(RoomSatelliteWords.open(sat, roomName: room.name))
    }

    /// "Raspberry Pi · voice · ab12cd3 · not paired".
    private func details(_ sat: HouseSatellite) -> String {
        var parts = [RoomSatelliteWords.boardLabel(sat.board), sat.satType ?? "voice"]
        if let v = sat.version { parts.append(v) }
        if !sat.paired { parts.append(RoomSatelliteWords.notPaired) }
        return parts.joined(separator: " · ")
    }
}

/// A satellite's health as a pill: the server's state and words; an older
/// server's connected or not.
struct SatHealthPill: View {

    let sat: HouseSatellite

    var body: some View {
        if let h = sat.health, !h.label.isEmpty {
            HomeTonePill(label: h.label, tone: SatHealthState(h.state).tone)
        } else {
            HomeTonePill(
                label: sat.connected ? RoomSatelliteWords.connected : RoomSatelliteWords.notConnected,
                tone: sat.connected ? .ok : .idle
            )
        }
    }
}

/// "Upgrade all" (admin): how many need it, the button, while it runs who
/// and how long, the note that the room may stop listening, and each
/// satellite's outcome (`RoomUpgradeAll`).
struct RoomsUpgradeAllView: View {

    let model: RoomsModel
    let room: HouseRoom

    @State private var confirming = false

    var body: some View {
        let run = model.upgradeAll(for: room.roomID)
        let targets = roomUpgradeTargets(room)
        if !targets.isEmpty || run.busy || run.finished {
            VStack(alignment: .leading, spacing: 6) {
                if let p = run.progress {
                    TimelineView(.periodic(from: .now, by: 1)) { _ in
                        HStack(alignment: .firstTextBaseline, spacing: 6) {
                            Text(RoomUpgradeAllWords.progress(name: p.name, index: p.index, total: p.total))
                                .font(.footnote)
                                .fixedSize(horizontal: false, vertical: true)
                            Text(RoomUpgradeAllWords.clock(TokenHealth.monotonicMs() - p.startedAt))
                                .font(.caption.monospaced())
                                .foregroundStyle(Color.fgMuted)
                        }
                    }
                    Text(RoomUpgradeAllWords.note)
                        .font(.caption)
                        .foregroundStyle(Color.fgMuted)
                        .fixedSize(horizontal: false, vertical: true)
                } else {
                    Text(targets.isEmpty ? RoomUpgradeAllWords.finished : RoomUpgradeAllWords.pending(targets.count))
                        .font(.footnote)
                        .foregroundStyle(Color.fgMuted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if !targets.isEmpty || run.busy {
                    Button(run.busy ? RoomUpgradeAllWords.busyButton : RoomUpgradeAllWords.button) {
                        confirming = true
                    }
                    .buttonStyle(BrandFillButtonStyle())
                    .font(.subheadline)
                    .frame(minHeight: 44)
                    .disabled(run.busy)
                }
                ForEach(run.results) { r in
                    Text(r.line)
                        .font(.caption)
                        .foregroundStyle(r.outcome == .done ? Color.okInk : Color.warnInk)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(.quaternary.opacity(0.4), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            .alert(RoomUpgradeAllWords.button, isPresented: $confirming) {
                Button(RoomUpgradeAllWords.confirmButton) { model.runUpgradeAll(room) }
                Button(RoomAdminWords.cancel, role: .cancel) {}
            } message: {
                Text(RoomUpgradeAllWords.confirm(
                    names: targets.map { satelliteDisplayName($0, roomName: room.name) },
                    roomName: room.name
                ))
            }
        }
    }
}

// ---------------------------------------------------------------------------
// One satellite, inside its room
// ---------------------------------------------------------------------------

/// One satellite's own controls inside the Satellites tab (the dashboard's
/// SatDeviceView): its health and what needs attention, its facts, its
/// volume, its maintenance (Restart satellite, Upgrade satellite) and its
/// settings. Every call takes the satellite's own id (contract §8). There is
/// no separate satellite screen any more.
///
/// What the dashboard also has here and this phone leaves to it, as before:
/// reset pairing, retire, wake words, mic DSP, the support switch, logs and
/// diagnostics (``RoomAdmin``'s "left for the dashboard").
struct RoomsSatelliteDeviceView: View {

    let shell: ShellModel
    let model: RoomsModel
    let sat: HouseSatellite

    /// Its room, or nil for a satellite in no room yet.
    let room: HouseRoom?

    /// Back to the room's list of satellites; nil when there is none.
    let onBack: (() -> Void)?

    /// Say "Not in a room yet" (contract §7 rule 2).
    var notInARoom = false

    @State private var reads: RoomsRoomModel?

    private var name: String { satelliteDisplayName(sat, roomName: room?.name) }

    var body: some View {
        let device = model.deviceRow(sat)
        VStack(alignment: .leading, spacing: 16) {
            header
            if notInARoom {
                Text(RoomSatelliteWords.notInARoomYet)
                    .font(.footnote)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            reasons
            facts(device)
            if let reads {
                if device.online {
                    RoomsVolumeSection(model: model, reads: reads, room: device, who: name)
                }
                RoomsSatelliteHealthSection(model: model, reads: reads, device: device, sat: sat)
                RoomsMaintenanceSection(shell: shell, model: model, device: device, sat: sat, who: name)
                // Its own configuration only when IT offers one (its own
                // `supports`, never its speaker's): a phone in room mode
                // with no list keeps its settings on the phone.
                if roomsCan(device, "config") {
                    RoomsSettingsTabView(shell: shell, model: model, reads: reads, room: device, part: .device)
                } else {
                    Text(roomsIsPhoneBoard(device.board)
                         ? RoomSatelliteWords.phoneSettingsStayOnPhone : RoomSatelliteWords.settingsStayOnDevice)
                        .font(.footnote)
                        .foregroundStyle(Color.fgMuted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .onAppear { take() }
        .onChange(of: sat.satelliteID) { _, _ in take() }
    }

    private func take() {
        let r = model.reads(for: sat.satelliteID)
        r.refreshDevice()
        reads = r
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let onBack {
                Button(action: onBack) {
                    Label(RoomSatelliteWords.allSatellites, systemImage: "chevron.left")
                        .font(.subheadline)
                        .frame(minHeight: 44)
                        .contentShape(.rect)
                }
                .buttonStyle(.plain)
                .foregroundStyle(Color.brandInk)
            }
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                SatHealthGlyph(sat: sat)
                Text(name)
                    .font(.headline)
                    .accessibilityAddTraits(.isHeader)
                    .fixedSize(horizontal: false, vertical: true)
            }
            SatHealthPill(sat: sat)
        }
    }

    /// What needs attention, most serious first, each with its shape
    /// (`.sat-health-reasons`).
    @ViewBuilder
    private var reasons: some View {
        let list = sat.health?.reasons ?? []
        if !list.isEmpty {
            VStack(alignment: .leading, spacing: 4) {
                ForEach(list) { r in
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        SatShapeMark(state: r.mark)
                        Text(r.label)
                            .font(.footnote)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            .accessibilityElement(children: .combine)
            .accessibilityLabel(
                RoomSatelliteWords.reasonsHeading(name) + ": " + list.map(\.label).joined(separator: ", ")
            )
        }
    }

    private func facts(_ device: RoomsSatellite) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            RoomsReadRow(label: RoomSatelliteWords.satelliteID, value: sat.satelliteID, monospaced: true)
            RoomsReadRow(
                label: RoomSatelliteWords.type,
                value: (sat.satType ?? "voice") + (device.micEnabled ? "" : " · " + RoomSatelliteWords.voiceInputOff),
                monospaced: true
            )
            RoomsReadRow(label: RoomSatelliteWords.board, value: RoomSatelliteWords.boardLabel(sat.board))
            RoomsReadRow(
                label: RoomSatelliteWords.version,
                value: sat.version ?? device.version ?? RoomsStrings.dash,
                monospaced: true
            )
            RoomsReadRow(label: RoomSatelliteWords.lastHeard, value: satelliteLastHeard(sat, nowMs: model.clockMs))
            RoomsReadRow(
                label: RoomSatelliteWords.pairing,
                value: sat.paired ? RoomSatelliteWords.paired : RoomSatelliteWords.unpaired
            )
        }
    }
}

/// The volume (`VolumeSection`), for one satellite: the slider and the two
/// ±5 nudges, sent to the satellite's own id. Drawn only while it is
/// connected, as the dashboard does: the route answers 404 for one that
/// isn't.
struct RoomsVolumeSection: View {

    let model: RoomsModel
    let reads: RoomsRoomModel
    let room: RoomsSatellite
    let who: String

    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        let state = reads.volumeLevel(room)
        let serverKnown = roomsVolumeLevel(room) != nil
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                RoomsSectionLabel(text: RoomsStrings.volumeLabel)
                Text(state.known ? "\(state.level)%" : RoomsStrings.volumeUnknown)
                    .font(.subheadline.monospacedDigit())
                    .fixedSize(horizontal: false, vertical: true)
            }
            if typeSize.isAccessibilitySize {
                VStack(alignment: .leading, spacing: 8) {
                    slider(state.level)
                    nudges
                }
            } else {
                HStack(spacing: 8) {
                    slider(state.level)
                    nudges
                }
            }
            Text(RoomsStrings.volumeHelp(room: who, levelKnown: serverKnown, online: room.online))
                .font(.footnote)
                .foregroundStyle(Color.fgMuted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func slider(_ level: Int) -> some View {
        Slider(
            value: Binding(
                get: { Double(level) },
                set: { model.volumeDragged(room, to: Int($0.rounded())) }
            ),
            in: 0...100,
            step: 1
        )
        .tint(Color.brand)
        .accessibilityLabel(RoomsStrings.volumeFor(room: who))
        .accessibilityValue("\(level)%")
        .disabled(!room.online)
    }

    private var nudges: some View {
        HStack(spacing: 4) {
            nudge("speaker.minus", by: -5, label: RoomsStrings.quieter)
            nudge("speaker.plus", by: 5, label: RoomsStrings.louder)
        }
    }

    private func nudge(_ glyph: String, by delta: Int, label: String) -> some View {
        Button {
            model.volumeNudged(room, by: delta)
        } label: {
            Image(systemName: glyph)
                .font(.body)
                .frame(minWidth: 44, minHeight: 44)
                .contentShape(.rect)
        }
        .buttonStyle(.plain)
        .foregroundStyle(Color.brandInk)
        .accessibilityLabel(label)
        .disabled(!room.online)
    }
}

/// The satellite's own health document (`SatHealthCard`'s two facts this
/// phone shows): a reboot it asks for, and how its last boot's network step
/// went.
struct RoomsSatelliteHealthSection: View {

    let model: RoomsModel
    let reads: RoomsRoomModel
    let device: RoomsSatellite
    let sat: HouseSatellite

    var body: some View {
        let health = reads.health.data
        let reboot = roomsRebootLine(health)
        let step = roomsNetStepLine(health)
        if reboot != nil || step != nil {
            VStack(alignment: .leading, spacing: 8) {
                if let reboot {
                    HomeTonePill(label: RoomsStrings.rebootNeeded, tone: .warn)
                    Text(reboot)
                        .font(.footnote)
                        .foregroundStyle(Color.warnInk)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let step {
                    VStack(alignment: .leading, spacing: 2) {
                        RoomsSectionLabel(text: RoomsStrings.bootNetworkStep)
                        Text(step.word)
                            .font(.subheadline)
                            .foregroundStyle(step.tone.inkColour)
                            .fixedSize(horizontal: false, vertical: true)
                        if let detail = step.detail {
                            Text(detail)
                                .font(.caption)
                                .foregroundStyle(Color.fgMuted)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        if let early = step.early {
                            Text(early)
                                .font(.caption)
                                .foregroundStyle(Color.fgMuted)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        if let host = step.hostname {
                            Text(RoomsStrings.hostName(host))
                                .font(.caption.monospaced())
                                .foregroundStyle(Color.fgMuted)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }
            }
        }
    }
}

/// Restart satellite and Upgrade satellite (the dashboard's SatMaintenance),
/// as admin on this phone and after the dashboard's own confirms, through
/// ``AdminSession/act(_:)``; otherwise one line saying where they are.
struct RoomsMaintenanceSection: View {

    let shell: ShellModel
    let model: RoomsModel
    let device: RoomsSatellite
    let sat: HouseSatellite
    let who: String

    @Environment(\.dynamicTypeSize) private var typeSize

    @State private var roomAdmin: RoomAdminModel?
    @State private var confirming: RoomMaintenanceConfirm?
    /// The house the confirm was opened on: the action goes only there.
    @State private var confirmHouse: String?

    private var adminHeld: Bool {
        roomAdminHeld(shell.admin.state, sharedScreen: shell.visibility.sharedScreen)
    }

    var body: some View {
        let b = SatelliteMaintenanceButtons(
            device: device, sat: sat, coreSha: model.coreSha,
            restarting: roomAdmin?.restarting == true, asking: roomAdmin?.asking == true
        )
        VStack(alignment: .leading, spacing: 8) {
            RoomsSectionLabel(text: RoomsStrings.maintenanceLabel)
            if b.upgradePrimary, !b.upgrading {
                HomeTonePill(label: RoomsStrings.needsUpgrade, tone: .warn)
            }
            if b.upgrading {
                Text(RoomsStrings.upgradeUnderWay)
                    .font(.footnote)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if adminHeld {
                buttons(b)
            } else {
                Text(shell.visibility.sharedScreen ? RoomsStrings.upgradeIsOnTheDashboard : RoomAdminWords.maintenanceOrPhone)
                    .font(.footnote)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .task(id: adminHeld) {
            if roomAdmin == nil { roomAdmin = RoomAdminModel(admin: shell.container.admin) }
            if !adminHeld { roomAdmin?.forget() }
        }
        .alert(
            confirming?.title ?? "",
            isPresented: Binding(get: { confirming != nil }, set: { if !$0 { confirming = nil } }),
            presenting: confirming
        ) { what in
            Button(what.button) { run(what) }
            Button(RoomAdminWords.cancel, role: .cancel) {}
        } message: { what in
            Text(what.body)
        }
    }

    @ViewBuilder
    private func buttons(_ b: SatelliteMaintenanceButtons) -> some View {
        let restart = Button(RoomAdminWords.restart) {
            confirmHouse = ServerCredentials.normalize(shell.container.store.serverURL)
            confirming = .restart(room: who)
        }
        .buttonStyle(InkOutlineButtonStyle())
        .font(.subheadline)
        .frame(minHeight: 44)
        .disabled(!b.restartEnabled)
        let upgrade = Group {
            if b.upgradePrimary {
                Button(b.upgradeLabel) {
                    confirmHouse = ServerCredentials.normalize(shell.container.store.serverURL)
                    confirming = .upgrade(room: who, coreSha: model.coreSha)
                }
                    .buttonStyle(BrandFillButtonStyle())
            } else {
                Button(b.upgradeLabel) {
                    confirmHouse = ServerCredentials.normalize(shell.container.store.serverURL)
                    confirming = .upgrade(room: who, coreSha: model.coreSha)
                }
                    .buttonStyle(InkOutlineButtonStyle())
            }
        }
        .font(.subheadline)
        .frame(minHeight: 44)
        .disabled(!b.upgradeEnabled)
        if typeSize.isAccessibilitySize {
            VStack(alignment: .leading, spacing: 8) { restart; upgrade }
        } else {
            HStack(spacing: 8) { restart; upgrade }
        }
        if let why = b.notOffered {
            Text(why)
                .font(.caption)
                .foregroundStyle(Color.fgMuted)
                .fixedSize(horizontal: false, vertical: true)
        }
        if let problem = roomAdmin?.problem, !b.upgrading {
            Text(problem)
                .font(.footnote)
                .foregroundStyle(Color.errInk)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    /// One confirmed action, to the satellite's own id: its toast, and for
    /// an upgrade both reads again so the server's record holds the buttons.
    private func run(_ what: RoomMaintenanceConfirm) {
        guard let zone = roomAdmin else { return }
        let id = sat.satelliteID
        let who = who
        let online = device.online
        let house = confirmHouse
        Task { @MainActor in
            guard online else {
                model.setToast(RoomSatelliteWords.isOffline(who))
                return
            }
            switch what {
            case .restart:
                model.setToast(await zone.restart(id, who: who, house: house))
            case .upgrade:
                let out = await zone.upgrade(id, who: who, house: house)
                model.setToast(out.said)
                if out.reread {
                    model.roster.refresh()
                    model.houseRooms.refresh()
                }
            }
        }
    }
}

/// Which confirm is up, with the dashboard's words. `room` is the name the
/// sentence says (the satellite's name, else its id).
enum RoomMaintenanceConfirm: Equatable {
    case restart(room: String)
    case upgrade(room: String, coreSha: String?)

    var title: String {
        switch self {
        case .restart: return RoomAdminWords.restart
        case .upgrade: return RoomAdminWords.upgrade
        }
    }

    var body: String {
        switch self {
        case .restart(let room): return RoomAdminWords.restartConfirm(room)
        case .upgrade(let room, let sha): return RoomAdminWords.upgradeConfirm(room, coreSha: sha)
        }
    }

    var button: String {
        switch self {
        case .restart: return RoomAdminWords.restartConfirmButton
        case .upgrade: return RoomAdminWords.upgradeConfirmButton
        }
    }
}
