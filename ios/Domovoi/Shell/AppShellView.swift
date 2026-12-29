import DomovoiKit
import SwiftUI

/// The root of the app: whichever of the shell's states is current, plus the
/// things that are owned **above** both shells.
///
/// Every decision this file looks like it is making has already been made in
/// `DomovoiKit` and tested there: which state the shell is in
/// (``ShellModel/screen``), what it looks like (``ShellModel/chrome``), which
/// launcher to draw (``shellLayout(idiom:width:)``), which tabs the bar has
/// (``ShellModel/phoneBar``). **Nothing in this target is compiled by
/// `ios/scripts/pkgtest.sh`** — it tests the packages, and the app target has
/// never been through `xcodebuild` (`ios/README.md`) — so a view here that
/// decided anything would be a decision nothing checks.
///
/// ### What a person has to confirm on a Simulator
///
/// Listed in `design-notes/ios/I1C2-REPORT.md` §6, because this file could
/// not be run, let alone looked at, in the batch that wrote it.
struct AppShellView: View {

    @State private var model: ShellModel
    @Environment(\.scenePhase) private var scenePhase

    /// Kids' room listen-in (1.6.0): owned here, above every tab, so a
    /// listen-in outlives a change of tab and its banner sits above every
    /// screen (``KidsListenBanner``). Built on first appearance: it needs the
    /// container.
    @State private var listen: KidsListenModel?

    init(model: ShellModel) {
        _model = State(initialValue: model)
    }

    var body: some View {
        content
            // A change of whose phone this is rebuilds every screen
            // (core-0133): nothing a view or its model held for the previous
            // owner survives (``ShellModel/rebuildEpoch``).
            .id(model.rebuildEpoch)
            // And while it runs, nothing else is drawn or takes input.
            .overlay {
                if let text = model.clearingText {
                    OwnerClearingView(text: text)
                }
            }
            // The toast is here for the same reason the sheets are: it is
            // raised by the picker, by the pairing screen and by Settings,
            // and the shell underneath any of them can swap while it is up
            // (map §7.10, ``ShellModel/toast``).
            .overlay(alignment: .bottom) {
                if let toast = model.toast {
                    // A server notice can run to 4,000 characters (a forget
                    // notice names everyone involved): short text is drawn as
                    // it is, and a long one scrolls inside a bounded height
                    // instead of running off the screen.
                    ViewThatFits(in: .vertical) {
                        Text(toast.text)
                            .font(.footnote)
                            .multilineTextAlignment(.center)
                            .fixedSize(horizontal: false, vertical: true)
                        ScrollView {
                            Text(toast.text)
                                .font(.footnote)
                                .multilineTextAlignment(.center)
                                .frame(maxWidth: .infinity)
                        }
                    }
                        .frame(maxHeight: 280)
                        .padding(.horizontal, 14)
                        .padding(.vertical, 9)
                        .frame(minHeight: toast.isNotice ? 44 : nil)
                        .background(.thickMaterial, in: toast.isNotice ? AnyShape(RoundedRectangle(cornerRadius: 16)) : AnyShape(Capsule()))
                        .padding(.horizontal, 16)
                        .padding(.bottom, 28)
                        .transition(.opacity)
                        .onTapGesture { model.dismissToast() }
                        // A notice stays until it is tapped: say so.
                        .accessibilityAddTraits(toast.isNotice ? .isButton : .isStaticText)
                        .accessibilityHint(toast.isNotice ? Text("double tap to dismiss") : Text(""))
                        .id(toast.id)
                }
            }
            // A held announcement the house never said: the server's own
            // sentence, which stays until it is tapped away
            // (``HeldAnnouncements``).
            .overlay(alignment: .top) {
                VStack(spacing: 8) {
                    ForEach(model.container.heldAnnouncements.notices) { notice in
                        // The server's words, then a visible "dismiss" (Android's
                        // `HeldAnnouncementNotice.kt:49`). A tap on the words
                        // dismisses too; VoiceOver reads the words, then a button.
                        VStack(alignment: .leading, spacing: 0) {
                            Text(notice.text)
                                .font(.footnote)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .contentShape(Rectangle())
                                .onTapGesture { model.container.heldAnnouncements.dismiss(notice.id) }
                            Button(HeldAnnouncementStrings.dismiss) {
                                model.container.heldAnnouncements.dismiss(notice.id)
                            }
                            .font(.footnote.weight(.semibold))
                            .foregroundStyle(Color.brandInk)
                            .frame(minWidth: 44, minHeight: 44, alignment: .leading)
                            .contentShape(Rectangle())
                        }
                        .padding(.horizontal, 14)
                        .padding(.top, 9)
                        .background(.thickMaterial, in: RoundedRectangle(cornerRadius: 14))
                        .accessibilityElement(children: .contain)
                    }
                }
                .padding(.top, 8)
                .padding(.horizontal, 16)
            }
            // Both sheets are owned HERE, above both shells, and that is not
            // stylistic (map §10.4): picking a side, or the server dropping
            // out of reach, swaps the shell underneath it, and a dialog owned
            // by a shell would vanish mid-use.
            //
            // **ONE `.sheet` modifier, over ``ShellSheet``.** This had two —
            // one per dialog — and two sheet presentations on a single view is
            // a long-standing SwiftUI hazard: the later modifier commonly
            // wins and the earlier silently never presents. It compiles, and
            // nothing in `pkgtest.sh` can see it, which is why a review found
            // it rather than a test. Which sheet is up is now one value with
            // one answer, decided in the package.
            .sheet(item: $model.sheet) { sheet in
                switch sheet {
                case .connection:
                    ConnectionDialogView(model: model)
                case .trustAgain:
                    TrustAgainSheet(model: model)
                }
            }
            .onChange(of: scenePhase, initial: true) { _, phase in
                // The sender is passed, so the decision and the send are one
                // call: with no sender the cadence slot is not consumed at
                // all (``ShellModel/registerSender``, and I1-C part 2's F9).
                model.scenePhaseChanged(to: ShellPhase(phase), sendRegister: model.registerSender)
                // Away chat's engine never runs in the background (1.5.0).
                model.away.controller.activeChanged(phase != .background)
            }
            // Away chat (1.5.0): at home is the shell's own reckoning; the
            // engine stops at once there, and a silent close since is asked
            // about (§8 item 8).
            .onChange(of: model.screen, initial: true) { _, screen in
                let home = !awayIsAway(screen)
                model.away.controller.homeChanged(atHome: home)
                if home { Task { await model.away.checkAtHome() } }
            }
            .onChange(of: model.inputs.serverURL) { _, _ in
                model.away.serverChanged()
                // Another house: a listen-in to this one ends (and says so).
                listen?.abandon()
            }
            // Kids' room listen-in (1.6.0) ends whenever whose phone this is
            // changes, or the app leaves the house's workspace (away, the
            // pairing screen, a lost connection).
            .onChange(of: model.rebuildEpoch) { _, _ in listen?.abandon() }
            .onChange(of: model.screen) { _, screen in
                if case .workspace = screen { return }
                listen?.abandon()
            }
            // A listen-in the house ended while its screen was hidden: say
            // why, once, over whatever is on screen.
            .onChange(of: listen?.state) { _, state in
                guard let listen, !listen.presented else { return }
                switch state {
                case .ended(let note)?, .failed(let note)?:
                    model.showToast(note)
                    listen.dismiss()
                default:
                    break
                }
            }
            .onAppear {
                if listen == nil { listen = KidsListenHost.make(shell: model) }
            }
            .onDisappear { listen?.abandon() }
            // The offer right after pairing.
            .alert(AwayStrings.settingsTitle, isPresented: Binding(
                get: { model.away.offerUp },
                set: { shown in if !shown && model.away.offerUp { model.away.offerAnswered(false) } }
            )) {
                Button(AwayStrings.offerYes) { model.away.offerAnswered(true) }
                Button(AwayStrings.offerNo, role: .cancel) { model.away.offerAnswered(false) }
            } message: {
                Text(AwayStrings.offer)
            }
            .task {
                // The socket is subscribed to in `DomovoiApp.init`, before it
                // is opened, and NOT here — this runs later, and a connect
                // that landed in between would be one whose capability
                // refresh and device register never happened.
                //
                // What is here is the first manifest fetch at launch, which
                // Android does by having `rememberCapabilities()` read once
                // when the shell composes. The socket's connect refreshes it
                // again; a manifest fetched twice costs one Open GET, and a
                // manifest never fetched hides both gated screens.
                await model.refreshCapabilities()
            }
    }

    @ViewBuilder
    private var content: some View {
        // A Domovoi nobody has claimed: one screen in place of the whole
        // workspace side — before the token card and the pairing screen, as
        // Android's `ShellContent` returns early for it (`AppShell.kt:317-322`).
        // The decision is ``unclaimedReplaces(_:blocks:)``, in the package.
        if unclaimedReplaces(model.screen, blocks: model.unclaimed.blocks) {
            UnclaimedServerView(model: model)
        } else {
            shellScreen
                // Over the workspace, not instead of it: a screen waiting on
                // a system sheet still gets its answer underneath
                // (``ShellModel/coversWorkspace``).
                .overlay {
                    if model.coversWorkspace {
                        LookingCoverView(serverName: model.serverChoice.title)
                    }
                }
        }
    }

    /// The screen, with the listen-in's banner above it and its screen as a
    /// sheet of its own (not a second `.sheet` on the root, see `body`).
    @ViewBuilder
    private var shellScreen: some View {
        if let listen {
            screenOfShell
                .environment(listen)
                .safeAreaInset(edge: .top, spacing: 0) {
                    if listen.state.isBusy {
                        KidsListenBanner(listen: listen)
                    }
                }
                .sheet(isPresented: Binding(
                    get: { listen.presented },
                    set: { listen.presented = $0 }
                ), onDismiss: {
                    // Hiding the screen never ends a listen-in; an ended one
                    // is put away.
                    if !listen.state.isBusy { listen.dismiss() }
                }) {
                    KidsListenScreen(listen: listen)
                }
        } else {
            screenOfShell
        }
    }

    @ViewBuilder
    private var screenOfShell: some View {
        switch model.screen {
        case .connecting:
            ConnectingView(serverName: model.serverChoice.title)
        case .localMedia:
            LocalShellView(model: model)
        case .workspace:
            WorkspaceView(model: model)
        case .pairing:
            PairingScreenView(model: model)
        case .tokenTroubleCard(let trouble):
            TokenTroubleCard(model: model, trouble: trouble)
        }
    }

}

extension ShellPhase {

    /// SwiftUI's phase, as the package's.
    ///
    /// `@unknown default` answers ``ShellPhase/background``, which is the safe
    /// direction: a phase this build has never heard of stops the
    /// reachability loop rather than leaving it running across something that
    /// might be a suspension. Stopping early costs a later fallback; stopping
    /// late drops a person beside a healthy server
    /// (``reachabilityAction(serverURL:connected:phase:)``).
    init(_ phase: ScenePhase) {
        switch phase {
        case .active: self = .active
        case .inactive: self = .inactive
        case .background: self = .background
        @unknown default: self = .background
        }
    }
}

/// "Clearing <Name>'s things from this phone…" (core-0133): over everything,
/// opaque, taking every touch, while whose the phone is changes and every
/// screen and cache is rebuilt (``ShellModel/clearingText``). No way out of
/// it but the refresh finishing.
struct OwnerClearingView: View {
    let text: String

    var body: some View {
        ZStack {
            Color(uiColor: .systemBackground).ignoresSafeArea()
            VStack(spacing: 16) {
                ProgressView()
                Text(text)
                    .font(.headline)
                    .multilineTextAlignment(.center)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 24)
            }
        }
        .contentShape(Rectangle())
        .onTapGesture {}
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isModal)
    }
}
