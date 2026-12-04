import DomovoiKit
import SwiftUI

/// People → a person → profile: **this phone** and **listening history**
/// (2026-11-12). `ThisPhoneSection` and `ListeningHistorySection`
/// (`android/.../ui/screens/people/ThisPhone.kt`, a1e611b6); every word and
/// rule is ``PeopleThisPhoneModel``'s and ``ListeningStrings``'.
///
/// Every press is the model's, never a `Task` held here: the profile is a
/// plain stack, but the model outlives a tab switch and checks the person and
/// the server it asked for before it shows an answer.
struct PersonThisPhoneSection: View {

    let person: Person
    let model: PeopleThisPhoneModel
    /// The roster, re-read after a claim that changed who has a phone.
    let onPeopleChanged: @MainActor () -> Void

    @Environment(\.openURL) private var openURL

    /// A press waiting on its warning (core-0133): claim (true) or "not me".
    @State private var warned: Warned?
    /// A warned press waiting on the on-phone chats question (owner
    /// decision): asked only when the phone holds chats of its own.
    @State private var askingChats: Warned?

    private struct Warned: Identifiable {
        let id = UUID()
        let claim: Bool
        let text: String
    }

    /// A press of the block's button: straight to the model, or first the
    /// warning that the previous owner's things will be hidden.
    private func request(claim: Bool) {
        if let text = model.ownerChangeWarning(person, claim: claim) {
            warned = Warned(claim: claim, text: text)
        } else {
            model.press(person, claim: claim, onPeopleChanged: onPeopleChanged)
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            thisPhone
                // The warning before a change of owner (core-0133), on its
                // own view: the clear dialog below has the section's.
                .alert(
                    ShellStrings.ownerChangeTitle(to: warned?.claim == true ? person.name : nil),
                    isPresented: Binding(get: { warned != nil }, set: { if !$0 { warned = nil } }),
                    presenting: warned
                ) { pending in
                    Button(ShellStrings.ownerChangeContinue, role: .destructive) {
                        if model.asksAboutPhoneChats(person, claim: pending.claim) {
                            // The next question once this alert has gone.
                            Task { @MainActor in askingChats = pending }
                        } else {
                            model.press(person, claim: pending.claim, onPeopleChanged: onPeopleChanged)
                        }
                    }
                    Button(ShellStrings.ownerChangeCancel, role: .cancel) {}
                } message: { pending in
                    Text(pending.text)
                }
            listening
                // Then, when the phone holds chats of its own: keep them,
                // delete them for good, or stop the change (Cancel).
                .alert(
                    ShellStrings.ownerChangeTitle(to: askingChats?.claim == true ? person.name : nil),
                    isPresented: Binding(get: { askingChats != nil }, set: { if !$0 { askingChats = nil } }),
                    presenting: askingChats
                ) { pending in
                    Button(ShellStrings.phoneChatsKeep) {
                        model.press(person, claim: pending.claim, phoneChats: .keep, onPeopleChanged: onPeopleChanged)
                    }
                    Button(ShellStrings.phoneChatsDelete, role: .destructive) {
                        model.press(person, claim: pending.claim, phoneChats: .delete, onPeopleChanged: onPeopleChanged)
                    }
                    Button(ShellStrings.phoneChatsCancel, role: .cancel) {}
                } message: { _ in
                    Text(ShellStrings.phoneChatsQuestion)
                }
        }
        .onAppear { model.show(person) }
        .onChange(of: person.id) { _, _ in model.show(person) }
        .alert(
            ListeningStrings.clearTitle(person.name),
            isPresented: Binding(
                get: { model.ask != nil },
                set: { if !$0 { model.dismissAsk() } }
            ),
            presenting: model.ask
        ) { ask in
            switch ask.check {
            case .allowed:
                Button(ListeningStrings.clearConfirm, role: .destructive) { model.confirmClear(person) }
                Button(ListeningStrings.cancel, role: .cancel) { model.dismissAsk() }
            case .notHere(_, _, let offers):
                if offers.contains(.openDashboard), let url = model.dashboardURL {
                    Button(ListeningStrings.openTheDashboard) {
                        model.dismissAsk()
                        openURL(url)
                    }
                }
                if offers.contains(.thisIsMe) {
                    Button(ListeningStrings.thisIsMe) {
                        model.dismissAsk()
                        request(claim: true)
                    }
                }
                // An admin can clear it (1.5.1): sign in here, then the
                // usual confirm, as the admin.
                if offers.contains(.signInAsAdmin) {
                    Button(model.adminLive ? ClaimHelpStrings.clearAsAdmin : ClaimStrings.signInAsAdmin) {
                        model.signInToClear(person)
                    }
                }
                Button(ListeningStrings.cancel, role: .cancel) { model.dismissAsk() }
            }
        } message: { ask in
            switch ask.check {
            case .allowed:
                Text(ListeningStrings.confirmText(name: person.name, count: model.count(for: person))
                     + "\n\n" + ListeningStrings.cantBeUndone)
            case .notHere(let sentence, let why, _):
                Text(sentence + "\n\n" + why)
            }
        }
    }

    // MARK: - this phone

    private var thisPhone: some View {
        let block = model.block(for: person)
        return VStack(alignment: .leading, spacing: 6) {
            Text(ListeningStrings.thisPhoneLabel)
                .font(.headline)
                .accessibilityAddTraits(.isHeader)
            Text(block.line)
                .font(.subheadline)
                .fixedSize(horizontal: false, vertical: true)
            // Unpaired, a claim would only be refused: no button.
            if model.paired, let action = block.action {
                actionButton(action)
            }
            Text(block.small)
                .font(.caption)
                .foregroundStyle(Color.fgMuted)
                .fixedSize(horizontal: false, vertical: true)
            // The house doesn't recognise this phone's key (core-0131): a
            // plain state, pointing to an admin. "Start fresh" lives in
            // Settings → Phones & browsers, behind its confirm.
            if model.needsAdminToReconnect, model.refusalHelp != .keyLost {
                Text(ShellStrings.needsAdminToReconnect)
                    .font(.footnote)
                    .foregroundStyle(Color.errInk)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let refused = model.refused {
                if let offer = model.offer(for: person) {
                    // Claim approval (1.5.0): ask their devices, or sign in
                    // as admin where this phone has it (then the claim again).
                    ClaimOfferView(
                        offer: offer, busy: model.busy, showsAdmin: model.offersAdminSignIn,
                        onAsk: { model.askDevices(offer) },
                        onAdmin: { model.retryAsAdmin(person, onPeopleChanged: onPeopleChanged) }
                    )
                } else if let help = model.refusalHelp {
                    refusalHelp(help, refused: refused)
                } else {
                    // The server's own sentence for a refusal — a 403 or 409
                    // is shown, never swallowed.
                    refusalText(refused.message)
                    if model.refusalOffersKeyAsk {
                        // Claimed before keys: its key needs a yes first.
                        keyAskButton
                    } else if model.refusalOffersDashboard, let url = model.dashboardURL {
                        // Only where this phone can't sign in as admin itself.
                        Button(ListeningStrings.openTheDashboard) { openURL(url) }
                            .font(.subheadline)
                            .foregroundStyle(Color.brandInk)
                            .frame(minHeight: 44)
                    }
                }
            }
            // This phone's ask, waiting or answered (it outlives the page).
            ClaimAskStatusView(claims: model.claims)
        }
    }

    private func refusalText(_ text: String) -> some View {
        Text(text)
            .font(.footnote)
            .foregroundStyle(Color.errInk)
            .fixedSize(horizontal: false, vertical: true)
    }

    /// A refusal with something to do about it in place (1.5.1, core-0204):
    /// the admin sign-in, or the key's own trouble in its own words.
    @ViewBuilder
    private func refusalHelp(_ help: ClaimRefusalHelp, refused: ClaimOutcome) -> some View {
        switch help {
        case .signInAsAdmin:
            refusalText(refused.message)
            if model.refusalOffersKeyAsk {
                // Claimed before keys: its key needs a yes first, from the
                // person's devices, or an admin does it here.
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 10) { keyAskButton; adminButton }
                    VStack(alignment: .leading, spacing: 8) { keyAskButton; adminButton }
                }
            } else {
                adminButton
            }
        case .keyUnreadable:
            refusalText(ClaimHelpStrings.keyUnreadable)
            Button(ClaimHelpStrings.tryAgain) { model.tryAgain(person, onPeopleChanged: onPeopleChanged) }
                .buttonStyle(.bordered)
                .disabled(model.busy)
                .frame(minHeight: 44)
        case .keyLost:
            refusalText(ClaimHelpStrings.keyLost)
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 10) { keyLostButtons }
                VStack(alignment: .leading, spacing: 8) { keyLostButtons }
            }
        case .updateApp:
            // No link: this app has no update page to open (it is built
            // from the repository, not installed from a store). An admin
            // can still confirm this phone.
            refusalText(ClaimHelpStrings.updateApp)
            if model.offersAdminSignIn { adminButton }
        }
    }

    @ViewBuilder private var keyLostButtons: some View {
        if model.lostKeyAskOffered {
            Button(ClaimHelpStrings.askAnAdmin) { model.askAnAdmin() }
                .buttonStyle(.bordered)
                .disabled(model.busy)
                .frame(minHeight: 44)
        }
        if model.offersAdminSignIn { adminButton }
    }

    /// "Ask <Name>'s devices": the device-key ask for a phone whose key
    /// needs a yes (`claim_needs_approval`).
    private var keyAskButton: some View {
        Button(ClaimStrings.askDevices(person.name)) { model.askForKey(person) }
            .font(.subheadline)
            .frame(minHeight: 44)
            .disabled(model.busy)
    }

    private var adminButton: some View {
        Button(ClaimStrings.signInAsAdmin) { model.retryAsAdmin(person, onPeopleChanged: onPeopleChanged) }
            .buttonStyle(.bordered)
            .disabled(model.busy)
            .frame(minHeight: 44)
    }

    @ViewBuilder
    private func actionButton(_ action: PhoneAction) -> some View {
        switch action {
        case .notMe:
            Button(ListeningStrings.notMe) { request(claim: false) }
                .buttonStyle(.bordered)
                .disabled(model.busy)
                .frame(minHeight: 44)
        case .itsTheirsInstead:
            Button(ListeningStrings.itsTheirsInstead(person.name)) { request(claim: true) }
            .buttonStyle(.bordered)
            .disabled(model.busy)
            .frame(minHeight: 44)
        case .thisIsMe:
            Button(ListeningStrings.thisIsMe) { request(claim: true) }
                .buttonStyle(BrandFillButtonStyle())
                .disabled(model.busy)
                .frame(minHeight: 44)
                .accessibilityLabel(ListeningStrings.thisIsMeDescription(person.name))
        }
    }

    // MARK: - listening history

    private var listening: some View {
        let counted = model.summary.data.map { !$0.off && $0.count(for: person.id) > 0 } ?? false
        return VStack(alignment: .leading, spacing: 6) {
            Text(ListeningStrings.listeningHistoryLabel)
                .font(.headline)
                .accessibilityAddTraits(.isHeader)
            Text(model.line(for: person))
                .font(.subheadline)
                .foregroundStyle(counted ? Color.primary : Color.fgMuted)
                .fixedSize(horizontal: false, vertical: true)
            if model.showsClear(for: person) {
                Button(ListeningStrings.clear, role: .destructive) { model.askToClear(person) }
                    .buttonStyle(.bordered)
                    .disabled(model.clearing)
                    .frame(minHeight: 44)
                    .accessibilityLabel(ListeningStrings.clearDescription(person.name))
            }
            if let refused = model.clearRefused {
                Text(refused)
                    .font(.footnote)
                    .foregroundStyle(Color.errInk)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Text(ListeningStrings.adminsOnly)
                .font(.caption)
                .foregroundStyle(Color.fgMuted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}
