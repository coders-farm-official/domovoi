import DomovoiKit
import SwiftUI

/// The overview tab — `SatOverviewTab.kt:70`.
///
/// The room-wide sections in Android's order: when the room was last heard
/// from and what its Wi-Fi is doing, what it is playing, the read rows, the
/// announce box, "Only reminders for this device" and the drop-in state.
///
/// 1.5.0 ("satellites live inside their room"): the volume, the version and
/// maintenance (Restart satellite, Upgrade satellite) belong to a satellite,
/// so they moved into the Satellites tab, on each satellite's own view
/// (``RoomsSatelliteDeviceView``), as the dashboard's room drawer has them.
///
/// ### What is not here, and why there is no control for it
///
/// * **Starting a drop-in between two ROOMS**: the peer picker and `start`
///   (`SatOverviewTab.kt:467-560`). The core's `/v1/admin/dropin/start` is
///   admin *security* (`domovoi/main.py:2649-2658`), so from this phone it
///   could only fail — and the owner settled it rather than leaving it to the
///   tier (answers 5 and 53): "phones never create room-to-room drop-ins",
///   and Android's button comes out too. **`hang up` is drawn** —
///   `/v1/admin/dropin/end` is device tier (`main.py:2718-2721`).
///
/// **"Drop in from this phone" is drawn** (`PhoneDropinRow`,
/// `PhoneDropinCall.kt:61`): The owner, answer 54. ``RoomsDropInRow`` is the
/// control and the call sheet; it is a device-tier socket of its own
/// (`main.py:7056`) and the only call it opens is this phone's into this
/// room.
///
/// Every write is ``RoomsModel``'s, never this view's: a section that holds
/// the request loses it when the tab changes under it.
struct RoomsOverviewView: View {

    /// For the drop-in row: this phone's device id and the client it calls
    /// with (D54).
    let shell: ShellModel

    let model: RoomsModel
    let reads: RoomsRoomModel
    let room: RoomsSatellite

    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            lastSeenAndWifi
            nowPlaying
            readRows
            announce
            timerScope
            dropIn
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    // MARK: - last connected, and the Wi-Fi pair (`SatOverviewTab.kt:88-157`)

    private var lastSeenAndWifi: some View {
        VStack(alignment: .leading, spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                RoomsSectionLabel(text: RoomsStrings.lastConnected)
                Text(roomsLastSeenText(room, nowMs: model.clockMs))
                    .font(.subheadline)
                    .fixedSize(horizontal: false, vertical: true)
                // The server's stamp as the server wrote it, said to be UTC
                // rather than converted: a stamp relabelled into the phone's
                // zone would disagree with the same row in the dashboard.
                //
                // **Only when there is one.** ``roomsRawStamp(_:)`` answers an
                // em dash for a room that has reported no stamp (the house's
                // roster carries no `last_connected_at` at all), and a
                // selectable monospaced em dash is both nothing to read and
                // two findings in Apple's audit, which named this very
                // element on train S004: `Hit area is too small` — 7.7 x 14.3
                // points, because `.textSelection(.enabled)` makes the text
                // interactive — and `Contrast failed`. The line above it
                // already says what is known (`active now`, or `3h ago`), so
                // the honest answer to an absent stamp is no second line.
                if roomsLastSeenISO(room) != nil {
                    Text(roomsRawStamp(room))
                        .font(.caption.monospaced())
                        .foregroundStyle(Color.fgMuted)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                }
            }
            wifiPair
        }
    }

    private var wifiPair: some View {
        let pair = roomsWifiOverview(room.wifi)
        return VStack(alignment: .leading, spacing: 2) {
            RoomsSectionLabel(text: RoomsStrings.wifiLabel)
            Text(pair.headline)
                .font(.subheadline)
                .foregroundStyle(pair.tone.inkColour)
                .fixedSize(horizontal: false, vertical: true)
            if !pair.detail.isEmpty {
                Text(pair.detail)
                    .font(.caption)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    // MARK: - now playing (`SatOverviewTab.kt:160-187`)

    @ViewBuilder
    private var nowPlaying: some View {
        VStack(alignment: .leading, spacing: 2) {
            RoomsSectionLabel(text: RoomsStrings.nowPlayingLabel)
            if roomsPlaying(room.nowPlaying) {
                let elapsed = roomsElapsedSec(room.nowPlaying, extraSec: model.extraSec)
                Text(songLine)
                    .font(.subheadline)
                    .fixedSize(horizontal: false, vertical: true)
                Text(roomsSongClock(elapsed: elapsed, duration: room.nowPlaying?.song?.durationSec))
                    .font(.caption.monospaced())
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                Text(RoomsStrings.nothingPlaying)
                    .font(.subheadline)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private var songLine: String {
        let title = roomsSongTitle(room.nowPlaying)
        guard let artist = room.nowPlaying?.song?.artist, !artist.isEmpty else { return title }
        return title + " · " + artist
    }

    // MARK: - the five read rows (`SatOverviewTab.kt:194-205`)

    private var readRows: some View {
        VStack(alignment: .leading, spacing: 10) {
            RoomsReadRow(label: RoomsStrings.roomIDLabel, value: room.roomID, monospaced: true)
            RoomsReadRow(label: RoomsStrings.voiceLabel, value: roomsVoiceText(room))
            RoomsReadRow(
                label: RoomsStrings.mpdPortsLabel,
                value: RoomsStrings.mpdPorts(control: room.mpdPorts?.control, http: room.mpdPorts?.http),
                monospaced: true
            )
            RoomsReadRow(
                label: RoomsStrings.streamLabel,
                value: room.nowPlaying?.streamURL
                    ?? RoomsStrings.streamFallback(http: room.mpdPorts?.http),
                monospaced: true
            )
        }
    }

    // MARK: - announce to this room (`AnnounceSection`, `SatOverviewTab.kt:336`)

    /// The field and `send`.
    ///
    /// The toast is decided by **`announced_to`, not by the status code**
    /// (``RoomsModel/announce(to:)``): a 200 with this room missing from the
    /// list means the socket under the server's active-sessions map is dead,
    /// and ``RoomsStrings/acceptedButDidNotPlay(_:)`` is the sentence that
    /// says so. That is the whole reason the answer is read at all.
    private var announce: some View {
        VStack(alignment: .leading, spacing: 6) {
            RoomsSectionLabel(text: RoomsStrings.announceTo(room: model.displayName(room.roomID)))
            if typeSize.isAccessibilitySize {
                VStack(alignment: .leading, spacing: 8) {
                    announceField
                    announceSend
                }
            } else {
                HStack(alignment: .center, spacing: 8) {
                    announceField
                    announceSend
                }
            }
        }
    }

    private var announceField: some View {
        TextField(
            RoomsStrings.announcePlaceholder(room: model.displayName(room.roomID)),
            text: Binding(get: { reads.announceDraft }, set: { reads.announceDraft = $0 }),
            // Owner answer 65's vertical leg. Train I005 measured one vertical-axis
            // field (Music's, at AX5: 1.70:1 with both `UITextField` placeholder
            // setters swizzled), and the swizzle did not reach it, so the hint is
            // passed as a prompt here too; whether the swizzle would reach this
            // particular field is unmeasured.
            prompt: ShellHintPrompt.text(RoomsStrings.announcePlaceholder(room: model.displayName(room.roomID))),
            axis: .vertical
        )
        .lineLimit(1...)
        .font(.subheadline)
        .padding(.horizontal, 8)
        .padding(.vertical, 10)
        .frame(minHeight: 44)
        .background(Color(.secondarySystemBackground), in: RoundedRectangle(cornerRadius: 8))
        .overlay {
            RoundedRectangle(cornerRadius: 8).strokeBorder(.quaternary)
        }
        // The **placeholder**, not the section label above it: that label is
        // drawn as a `Text` of its own, and two elements answering to one
        // name is what sends a tap to the heading instead of the field.
        .accessibilityLabel(RoomsStrings.announcePlaceholder(room: model.displayName(room.roomID)))
        // **No `submitLabel` and no `onSubmit`.** A vertical-axis field's
        // Return key makes a newline and `onSubmit` never fires, so a key
        // labelled `send` would lie — the defect measured in the Chat composer
        // and in Home's announce box on 2026-11-02. ``announceSend`` is the
        // control that announces and it is on screen at every width.
    }

    private var announceSend: some View {
        Button(RoomsStrings.send) {
            model.announce(to: room)
        }
        .buttonStyle(BrandFillButtonStyle())
        .font(.subheadline)
        .fixedSize(horizontal: false, vertical: true)
        .frame(minHeight: 44)
        .contentShape(.rect)
        // Disabled only while this room's own write is in flight. An empty
        // message and an offline room are **toasts**, not a greyed button:
        // "explicit feedback on the no-op branches — a silent bail reads as a
        // broken button" (the rule Home's announce follows too).
        .disabled(reads.busy != nil)
    }

    // MARK: - "Only reminders for this device" (`SatOverviewTab.kt:407`)

    private var timerScope: some View {
        VStack(alignment: .leading, spacing: 6) {
            RoomsSectionLabel(text: RoomsStrings.timersAndRemindersLabel)
            Toggle(
                RoomsStrings.timerScopeLabel,
                isOn: Binding(
                    get: { reads.timerScopeOn(room) },
                    set: { model.setTimerScope(room, on: $0) }
                )
            )
            .tint(Color.brand)
            .disabled(reads.busy != nil)
            .fixedSize(horizontal: false, vertical: true)
            Text(RoomsStrings.timerScopeHelp)
                .font(.footnote)
                .foregroundStyle(Color.fgMuted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    // MARK: - drop in (`DropInSection`, `SatOverviewTab.kt:467`)

    /// The state, `hang up` when there is a call, one line saying where a
    /// call between two *rooms* is started, and — always, whatever the state
    /// — "drop in from this phone".
    ///
    /// ### Why the row is drawn ONCE, outside the switch
    ///
    /// Because Android draws it once, outside the `when`, and says why in a
    /// comment worth quoting in full (`SatOverviewTab.kt:559-564`): "Always
    /// composed — gating on in_call_with would unmount the active call
    /// dialog the instant the room reports it's in a call (which is this very
    /// call), and the dialog's onDispose hangs up, killing the call on
    /// connect. The button self-disables during any call; the dialog stays up
    /// until the user hangs up."
    ///
    /// **Drawing it inside two branches of the switch is not the same thing**,
    /// which review round 2 found and the version of this comment it found
    /// got wrong. Branches of a `switch` inside a `@ViewBuilder` are distinct
    /// structural identities, so crossing from `.idle` to `.inCall` destroys
    /// the `.idle` row and builds a new one — and ``RoomsDropInRow``'s
    /// `@State showing` belongs to that identity, so the sheet goes with it.
    /// The roster really does cross that branch while this phone's own call is
    /// live: `domovoi/phone_dropin.py:144-147` puts the phone's call into
    /// `active_dropins`, `web/backend/api/satellites.py:2011-2018` computes
    /// `in_call_with` from exactly that list, and
    /// ``roomsDropInState(_:)`` answers `.inCall` the moment it is non-nil.
    /// Either outcome is a bug: `onDismiss` fires and hangs the call up on
    /// connect, or it does not and there is a live microphone in somebody's
    /// kitchen with no sheet, no elapsed time and no `mute`.
    ///
    /// One position in this `VStack` is one identity, so the row survives
    /// every state the room goes through.
    ///
    /// ### Including `.noAec`, which is also Android
    ///
    /// `PhoneDropinRow` is composed after the `when`'s `!s.full_duplex` arm as
    /// well, so a room with no echo-cancelling array draws the button
    /// **disabled** on both phones. That is not a control that cannot do what
    /// it says — it is unavailable, and the sentence saying why
    /// (``RoomsStrings/noAecMic``) is the line directly above it.
    ///
    /// **The row's own gate is Android's, term for term**:
    /// ``roomsPhoneDropInEnabled(_:callIsBusy:)`` is
    /// `s.online && s.full_duplex && s.in_call_with == null && !s.ringing_person`
    /// (`PhoneDropinCall.kt:91`) plus this phone's own call state, which the
    /// roster lags by a second. Review round 1 found the version that gated
    /// only on this phone's call: a room already in a drop-in with a third
    /// party offered a button whose every press could only get `target_busy`.
    @ViewBuilder
    private var dropIn: some View {
        VStack(alignment: .leading, spacing: 6) {
            RoomsSectionLabel(text: RoomsStrings.dropInLabel)
            switch roomsDropInState(room) {
            case .inCall(let peer):
                Text(RoomsStrings.inCallWith(peer))
                    .font(.subheadline)
                    .foregroundStyle(Color.warnInk)
                    .fixedSize(horizontal: false, vertical: true)
                // **Bordered, as Android's is** — an `OutlinedButton`
                // (`SatOverviewTab.kt:520-524`), where the drop-in *dialog*'s
                // end button is filled (`PhoneDropinCall.kt:180-183`) and so
                // is ``DropInCallSheet``'s. The two are not a mismatch and
                // not an oversight: this one ends a call between two rooms
                // that somebody else started, in a row of a list, and that
                // one ends this phone's own call on the sheet that *is* the
                // call. Review 4 §4.2 asked for the pair to agree with
                // Android, and it does — each side, separately.
                //
                // The tint is the **ink** token and not ``Color/danger``:
                // this draws its own label, so the colour has to be one that
                // is readable as text on the card (rule §3), where a
                // filled button needs the fill/`dangerFg` pair the sheet
                // uses (``DangerFillButtonStyle``). A prominent button tinted
                // with the ink draws white on it, 2.99:1 on the dark
                // `#FF5F5B` (``DangerInk/whiteOnTheDarkFillRatio``).
                Button(RoomsStrings.hangUp) {
                    model.hangUp(room)
                }
                //
                // **No fill** (unit mx-ink): Android's control is an
                // `OutlinedButton` (`SatOverviewTab.kt:520`), and `.bordered`
                // read the ink on a wash of itself — 4.50:1 on white, 4.16:1
                // on a grey card, by the tokens. ``InkOutlineButtonStyle``
                // keeps the red ink on the bare surface (6.08 / 5.58).
                .buttonStyle(InkOutlineButtonStyle(ink: .errInk))
                .font(.subheadline)
                Text(RoomsStrings.dropInHelp)
                    .font(.footnote)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
            case .ringingPerson:
                // The room is ringing someone's phone: the dashboard's
                // `calling someone…` with `hang up` (`satellites.jsx`), the
                // same route as a call's.
                Text(RoomsStrings.callingSomeone)
                    .font(.subheadline)
                    .foregroundStyle(Color.warnInk)
                    .fixedSize(horizontal: false, vertical: true)
                Button(RoomsStrings.hangUp) {
                    model.hangUp(room)
                }
                .buttonStyle(InkOutlineButtonStyle(ink: .errInk))
                .font(.subheadline)
            case .noAec:
                // A fact about the hardware: the core would answer
                // `target_no_aec` (`phone_dropin.py:84-85`), so this is the
                // reason the row below is unavailable, written where it can
                // be read. Android draws the same pair.
                Text(RoomsStrings.noAecMic)
                    .font(.footnote)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
            case .idle:
                Text(RoomsStrings.dropInStartIsOnTheDashboard)
                    .font(.footnote)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            // Outside the switch, and that is the whole point — see above.
            RoomsDropInRow(shell: shell, model: model, room: room)
        }
    }
}
