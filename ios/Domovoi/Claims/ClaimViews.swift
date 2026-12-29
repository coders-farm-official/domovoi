import DomovoiKit
import SwiftUI

// Claim approval (1.5.0): the iPhone's half of `web/static/claim_approval.jsx`.
// Every word is ``ClaimStrings``' and every decision ``ClaimModel``'s, both in
// the package and tested there; these views only draw them.

/// "Ask <Name>'s devices" / "Sign in as admin" after the house said another
/// device holds that person (`claimed_elsewhere`). The house's sentence is
/// shown as it came.
struct ClaimOfferView: View {

    let offer: ClaimOffer
    let busy: Bool
    let showsAdmin: Bool
    let onAsk: () -> Void
    let onAdmin: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(offer.detail)
                .font(.footnote)
                .fixedSize(horizontal: false, vertical: true)
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 10) { buttons }
                VStack(alignment: .leading, spacing: 8) { buttons }
            }
        }
    }

    @ViewBuilder private var buttons: some View {
        if offer.approvalAvailable {
            Button(ClaimStrings.askDevices(offer.personName), action: onAsk)
                .buttonStyle(BrandFillButtonStyle())
                .disabled(busy)
                .frame(minHeight: 44)
        }
        if showsAdmin {
            Button(ClaimStrings.signInAsAdmin, action: onAdmin)
                .buttonStyle(.bordered)
                .disabled(busy)
                .frame(minHeight: 44)
        }
    }
}

/// This phone's ask, waiting or answered: "Waiting for one of <Name>'s
/// devices to say yes…" with its code and Cancel, then the outcome with OK.
/// The device-key ask is drawn by ``ClaimNoticesView`` instead.
struct ClaimAskStatusView: View {

    let claims: ClaimModel

    var body: some View {
        if let ask = claims.ask, ask.kind != .deviceKey {
            VStack(alignment: .leading, spacing: 8) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    if ask.pending { ProgressView().controlSize(.small) }
                    Text(ClaimStrings.line(ask))
                        .font(.subheadline)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if ask.pending, let code = ask.matchCode {
                    Text(ClaimStrings.code(code))
                        .font(.footnote.monospaced())
                        .foregroundStyle(Color.fgMuted)
                }
                if ask.pending {
                    Button(ClaimStrings.cancel) { Task { await claims.cancel() } }
                        .buttonStyle(.bordered)
                        .frame(minHeight: 44)
                } else {
                    Button(ClaimStrings.ok) { claims.clear() }
                        .buttonStyle(.bordered)
                        .frame(minHeight: 44)
                }
            }
            .accessibilityElement(children: .contain)
        }
    }
}

/// The notices claim approval raises on every screen, above the workspace:
/// the approval cards for this phone's person, "someone asked to replace
/// this phone's key", and the device key that needs a yes (with its ask).
struct ClaimNoticesView: View {

    let model: ShellModel

    @State private var typing: ClaimApproverRow?
    @State private var typed = ""

    private var claims: ClaimModel { model.claims }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ForEach(claims.cards) { row in card(row) }
            // 1.5.1: someone waits for an admin, and nobody is signed in as
            // admin here: how many, never who.
            if let waiting = claims.waitingHint {
                notice(text: ClaimStrings.waitingLine(waiting.count), detail: ClaimStrings.signInToSeeWho, tone: nil) {
                    Button(ClaimStrings.signInLower) { Task { await claims.signInAsAdmin() } }
                        .buttonStyle(BrandFillButtonStyle())
                    Button(ClaimStrings.dismiss) { claims.dismissWaiting() }
                        .buttonStyle(.bordered)
                }
            }
            if let note = claims.answerNote {
                notice(text: note, detail: nil, tone: Color.warnInk) {
                    Button(ClaimStrings.ok) { claims.dismissAnswerNote() }.buttonStyle(.bordered)
                }
            }
            ForEach(claims.replaceAsks, id: \.self) { rid in
                notice(text: ClaimStrings.replaceAsked, detail: ClaimStrings.replaceDetail, tone: Color.warnInk) {
                    Button(ClaimStrings.noKeepMine) { Task { await claims.refuseReplace(rid) } }
                        .buttonStyle(.bordered)
                        .disabled(claims.refusing == rid)
                    Button(ClaimStrings.dismiss) { claims.dismissReplace(rid) }
                        .buttonStyle(.bordered)
                }
            }
            if let pending = claims.keyPending {
                notice(
                    text: pending.reason == "lost" ? ClaimStrings.keyLost : ClaimStrings.keyNeedsYes,
                    detail: pending.askDevices
                        ? ClaimStrings.keyAskDevices(pending.personName ?? "") : ClaimStrings.keyAskAdmin,
                    tone: nil
                ) {
                    Button(ClaimStrings.ask) { Task { await claims.askForKey() } }
                        .buttonStyle(BrandFillButtonStyle())
                    Button(ClaimStrings.dismiss) { claims.keyNoticeDismissed = true }
                        .buttonStyle(.bordered)
                }
            }
            if let ask = claims.ask, ask.kind == .deviceKey {
                notice(
                    text: ClaimStrings.keyLine(ask),
                    detail: ask.pending ? ask.matchCode.map(ClaimStrings.keyCode) : nil,
                    tone: nil
                ) {
                    if ask.pending {
                        Button(ClaimStrings.cancel) { Task { await claims.cancel() } }.buttonStyle(.bordered)
                    } else {
                        Button(ClaimStrings.ok) { claims.clear() }.buttonStyle(.bordered)
                    }
                }
            }
        }
        .padding(.horizontal, hasAny ? 12 : 0)
        .padding(.vertical, hasAny ? 6 : 0)
        // Read for whoever the phone belongs to now.
        .task(id: model.ownerRevision) { await claims.refreshApprovals() }
        .alert(
            ClaimStrings.typeCodeTitle,
            isPresented: Binding(get: { typing != nil }, set: { if !$0 { typing = nil } }),
            presenting: typing
        ) { row in
            TextField(ClaimStrings.typeCodePrompt(row.askerName), text: $typed)
                .keyboardType(.numberPad)
            Button(ClaimStrings.sayYes) {
                let code = typed
                typed = ""
                Task { await claims.answer(row, yes: true, code: code) }
            }
            Button(ClaimStrings.cancel, role: .cancel) { typed = "" }
        } message: { row in
            Text(ClaimStrings.typeCodePrompt(row.askerName))
        }
    }

    private var hasAny: Bool {
        !claims.cards.isEmpty || claims.waitingHint != nil || claims.answerNote != nil || !claims.replaceAsks.isEmpty
            || claims.keyPending != nil || claims.ask?.kind == .deviceKey
    }

    private func card(_ row: ClaimApproverRow) -> some View {
        // An admin_only replacement: only a live admin may say yes.
        let yesOffered = claims.offersYes(row)
        // A device-key yes types the asker's code (first key or
        // replacement); a replacement or a key in use takes a live admin.
        let detail: String? = !yesOffered
            ? (row.adminOnly ? ClaimStrings.adminOnly : ClaimStrings.replaceAdminOnly)
            : row.asksForCode ? ClaimStrings.typeTheCodeToSayYes
            : ClaimStrings.claimDetail(row, owner: claims.approverOwner, adminLive: claims.adminLive)
        let busy = claims.answering == row.id
        return notice(text: ClaimStrings.approverCard(row, personName: row.personName ?? claims.approverName),
                      detail: detail, tone: nil) {
            if yesOffered {
                Button(row.kind == "new_person" ? ClaimStrings.yesAddThem : ClaimStrings.yes) {
                    if row.asksForCode {
                        typed = ""
                        typing = row
                    } else {
                        Task { await claims.answer(row, yes: true) }
                    }
                }
                .buttonStyle(BrandFillButtonStyle())
                .disabled(busy)
            }
            // Only a live admin can say yes to this one (1.5.1, core-0204):
            // sign in here, and the card offers Yes once that lands.
            if !yesOffered, claims.offersAdminSignIn, !claims.adminLive {
                Button(ClaimStrings.signInAsAdmin) { Task { await claims.signInAsAdmin() } }
                    .buttonStyle(.bordered)
                    .disabled(busy)
            }
            Button(ClaimStrings.no) { Task { await claims.answer(row, yes: false) } }
                .buttonStyle(.bordered)
                .disabled(busy)
        }
    }

    private func notice<Actions: View>(
        text: String, detail: String?, tone: Color?, @ViewBuilder actions: () -> Actions
    ) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(text)
                .font(.subheadline)
                .foregroundStyle(tone ?? Color.primary)
                .fixedSize(horizontal: false, vertical: true)
            if let detail {
                Text(detail)
                    .font(.footnote)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 10) { actions() }
                VStack(alignment: .leading, spacing: 8) { actions() }
            }
            .frame(minHeight: 44)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.quaternary.opacity(0.4), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .accessibilityElement(children: .contain)
    }
}

/// Settings, under its title (1.5.1, the web's SidebarFooter): whose this
/// phone is and the admin state under it; "Shared screen" for a shared one;
/// for a phone that is nobody's, today's words and "who’s using this?".
struct WhoseDeviceView: View {

    let model: ShellModel

    var body: some View {
        let lines = model.whoseDevice
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 10) {
                PersonAvatarBubble(name: lines.title, size: 28)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 2) {
                    Text(verbatim: lines.title)
                        .font(.subheadline.weight(.semibold))
                        .fixedSize(horizontal: false, vertical: true)
                    if let admin = lines.admin { adminLine(admin) }
                    if lines.offersWhoIsUsing {
                        Button(ClaimStrings.whoIsUsingThis) { model.whoIsUsingThis() }
                            .font(.footnote)
                            .buttonStyle(.borderless)
                            .frame(minHeight: 44)
                            .contentShape(.rect)
                    }
                }
            }
        }
        .accessibilityElement(children: .contain)
    }

    @ViewBuilder private func adminLine(_ admin: WhoseAdmin) -> some View {
        switch admin {
        case .notSignedIn(offersSignIn: true):
            HStack(spacing: 0) {
                Text(ClaimStrings.notSignedInAsAdmin + ClaimStrings.dotSeparator)
                    .foregroundStyle(Color.fgMuted)
                Button(ClaimStrings.signInLower) { Task { await model.claims.signInAsAdmin() } }
                    .buttonStyle(.borderless)
                    .frame(minHeight: 44)
                    .contentShape(.rect)
            }
            .font(.footnote)
        default:
            Text(ClaimStrings.adminLine(admin))
                .font(.footnote)
                .foregroundStyle(Color.fgMuted)
        }
    }
}

/// Home: "Who's using this phone?" on a paired phone that is nobody's
/// (``ClaimModel/whoIsUsingVisible``). The people's names, "Someone new?
/// Welcome!", "This is a shared screen" and "Not now" (hidden 7 days).
struct WhoIsUsingCard: View {

    let model: ShellModel

    @State private var adding = false
    @State private var newName = ""

    private var claims: ClaimModel { model.claims }

    var body: some View {
        if claims.whoIsUsingVisible {
            VStack(alignment: .leading, spacing: 12) {
                HStack(alignment: .bottom, spacing: 12) {
                    WhoCatView()
                    VStack(alignment: .leading, spacing: 4) {
                        Text(ClaimStrings.whoTitle)
                            .font(.headline)
                            .accessibilityAddTraits(.isHeader)
                            .fixedSize(horizontal: false, vertical: true)
                        Text(ClaimStrings.whoSub)
                            .font(.subheadline)
                            .foregroundStyle(Color.fgMuted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                if let ask = claims.ask, ask.kind != .deviceKey {
                    ClaimAskStatusView(claims: claims)
                } else {
                    choices
                }
            }
            .padding(16)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(.quaternary.opacity(0.4), in: RoundedRectangle(cornerRadius: 16, style: .continuous))
            .task { await claims.loadPeople() }
        }
    }

    @ViewBuilder private var choices: some View {
        // A household that could not be read says so and offers the read
        // again, rather than drawing a card with nobody on it.
        if claims.people == nil, claims.peopleFailed {
            HStack(spacing: 8) {
                Text(ClaimStrings.peopleNotRead)
                    .font(.footnote)
                    .foregroundStyle(Color.errInk)
                    .fixedSize(horizontal: false, vertical: true)
                Button(ClaimStrings.peopleTryAgain) { claims.retryPeople() }
                    .buttonStyle(.bordered)
                    .frame(minHeight: 44)
            }
        }
        FlowRow {
            ForEach(claims.people ?? []) { person in
                Button { Task { await claims.pick(person) } } label: {
                    HStack(spacing: 8) {
                        PersonAvatarBubble(name: person.name, size: 24)
                        Text(person.name)
                    }
                }
                .buttonStyle(.bordered)
                .disabled(claims.cardBusy)
                .frame(minHeight: 44)
            }
            Button(ClaimStrings.someoneNew) { adding.toggle() }
                .buttonStyle(.bordered)
                .disabled(claims.cardBusy)
                .frame(minHeight: 44)
        }
        if let offer = claims.cardOffer {
            ClaimOfferView(
                offer: offer, busy: claims.cardBusy, showsAdmin: claims.offersAdminSignIn,
                onAsk: { Task { if let said = await claims.askDevices(offer) { model.showToast(said) } } },
                onAdmin: { Task { _ = await claims.claimAsAdmin(offer) } }
            )
        }
        if adding {
            HStack(spacing: 8) {
                TextField(ClaimStrings.yourName, text: $newName)
                    .textFieldStyle(.roundedBorder)
                    .textContentType(.name)
                    .submitLabel(.done)
                    .onSubmit(addNew)
                Button(ClaimStrings.addMe, action: addNew)
                    .buttonStyle(BrandFillButtonStyle())
                    .disabled(claims.cardBusy || newName.trimmingCharacters(in: .whitespaces).isEmpty)
            }
        }
        if let dup = claims.cardDuplicate {
            VStack(alignment: .leading, spacing: 8) {
                Text(dup.detail)
                    .font(.footnote)
                    .fixedSize(horizontal: false, vertical: true)
                ForEach(dup.people) { person in
                    Button(ClaimStrings.thatsMe(person.name)) { Task { await claims.pick(person) } }
                        .buttonStyle(BrandFillButtonStyle())
                        .disabled(claims.cardBusy)
                }
            }
        }
        if let message = claims.cardMessage {
            Text(message)
                .font(.footnote)
                .foregroundStyle(Color.errInk)
                .fixedSize(horizontal: false, vertical: true)
        }
        FlowRow {
            Button(ClaimStrings.sharedScreen) { Task { await claims.markShared() } }
                .buttonStyle(.bordered)
                .disabled(claims.cardBusy)
                .frame(minHeight: 44)
            Button(ClaimStrings.notNow) { claims.notNow() }
                .buttonStyle(.borderless)
                .frame(minHeight: 44)
        }
    }

    private func addNew() {
        let name = newName
        Task {
            if await claims.addNew(name) {
                adding = false
                newName = ""
            }
        }
    }
}

/// People → the person → Devices: their phones and browsers and how each
/// was linked ("linked by approval from <device> on <date>"). Shown to the
/// person's own phone (or an admin); anyone else is answered 403 and sees
/// nothing.
struct PersonDevicesSection: View {

    let person: Person
    let claims: ClaimModel

    @State private var rows: [PersonDeviceRow]?

    var body: some View {
        Group {
            if let rows {
                VStack(alignment: .leading, spacing: 6) {
                    Text(ClaimStrings.devicesLabel)
                        .font(.headline)
                        .accessibilityAddTraits(.isHeader)
                    if rows.isEmpty {
                        Text(ClaimStrings.noDevices(person.name))
                            .font(.subheadline)
                            .foregroundStyle(Color.fgMuted)
                    }
                    ForEach(rows) { row in
                        VStack(alignment: .leading, spacing: 2) {
                            HStack(spacing: 8) {
                                Text(row.name).font(.subheadline.weight(.medium))
                                Text(row.kind).font(.caption.monospaced()).foregroundStyle(Color.fgMuted)
                                if row.thisDevice {
                                    Text(ClaimStrings.thisOne)
                                        .font(.caption)
                                        .foregroundStyle(Color.brandInk)
                                }
                            }
                            Text(row.how)
                                .font(.caption)
                                .foregroundStyle(Color.fgMuted)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .accessibilityElement(children: .combine)
                    }
                }
            }
        }
        .task(id: person.id) { rows = await claims.devices(of: person.id) }
    }
}

/// A row that wraps its buttons onto the next line rather than squeezing
/// them: the names in "Who's using this phone?" are as many as the house has.
struct FlowRow: Layout {
    var spacing: CGFloat = 8

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let width = proposal.width ?? .infinity
        var x: CGFloat = 0
        var y: CGFloat = 0
        var line: CGFloat = 0
        var widest: CGFloat = 0
        for view in subviews {
            let size = view.sizeThatFits(.unspecified)
            if x > 0, x + size.width > width {
                y += line + spacing
                x = 0
                line = 0
            }
            x += size.width + spacing
            line = max(line, size.height)
            widest = max(widest, x - spacing)
        }
        return CGSize(width: min(widest, width), height: y + line)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var x = bounds.minX
        var y = bounds.minY
        var line: CGFloat = 0
        for view in subviews {
            let size = view.sizeThatFits(.unspecified)
            if x > bounds.minX, x + size.width > bounds.maxX {
                y += line + spacing
                x = bounds.minX
                line = 0
            }
            view.place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(size))
            x += size.width + spacing
            line = max(line, size.height)
        }
    }
}
