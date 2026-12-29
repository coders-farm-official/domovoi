import DomovoiKit
import SwiftUI
import UniformTypeIdentifiers

/// Friends and connections on the phone (1.5.0; design §1's Friend Houses
/// jobs): accept or decline a friend request, remove or block a friend,
/// unblock a house, and save a copy of or delete a conversation (a friend's,
/// or a former friend's in a card of its own). The port of
/// `FriendHousesAdminZone.kt`. This tab is the only place a conversation is
/// saved or deleted from: the household views never offer either.
///
/// Save a copy reads the server's file through ``AdminSession/act(_:)`` and
/// hands it to the system's file exporter under the dashboard's file name
/// (``fhExportName(_:on:calendar:)``). Delete asks first in the dashboard's
/// words, with "Save a copy first" in the same question; after that save the
/// question comes back.
///
/// Only while this phone holds admin: the tab is not there otherwise
/// (``fhTabsFor(_:sharedScreen:)``). Signed in, it reads at once; kept only,
/// "show with Face ID" reads through ``AdminSession/act(_:)``, which every
/// change goes through as well. Making or adding friend files, this house's
/// name, renaming, verifying and apps stay on the dashboard
/// (``FhAdminWords/onDashboard``).
///
/// Every name and `last_error` came from another house: shown only through
/// ``FhPlainText``, as the rest of the folder (`domovoi/tests/test_ios_source_rules.py`).
struct FhConnectionsTab: View {

    let model: ShellModel
    let onChanged: () -> Void
    /// Changes when a friend house removed this one: read it all again.
    var reloadKey: String?

    @State private var zone: FriendHousesAdminModel?
    @State private var ask: FhAdminAsk?
    /// The friend whose Block is being asked, and the generation it was
    /// opened under: kept here, above the rows, so it (and its result) stay
    /// when the row goes, and it sends nothing once the house has changed.
    @State private var blocking: (friend: FhFriend, generation: Int)?
    /// The conversation whose Delete is being asked about.
    @State private var deleting: FhConversationTarget?
    /// A copy read and waiting for the exporter, and what asked for it.
    @State private var copy: FhCopyFile?
    @State private var copyName = ""
    @State private var askAgain: FhConversationTarget?

    private var live: Bool {
        if case .signedIn = model.admin.state { return true }
        return false
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            FhMutedLine(text: FhAdminWords.sub)
            if let zone {
                content(zone)
            }
            FhMutedLine(text: FhAdminWords.onDashboard)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        // A check can take minutes: it ends with the screen.
        .onDisappear { zone?.cancelChecks() }
        .onAppear {
            if zone == nil { zone = FriendHousesAdminModel(admin: model.container.admin, personScope: model.container.personScope) }
        }
        .onChange(of: zone?.generation) { _, _ in
            // Another house: no question about the last one stays open.
            ask = nil
            blocking = nil
        }
        .task(id: "\(live)|\(reloadKey ?? "")|\(zone?.generation ?? 0)") {
            if zone == nil { zone = FriendHousesAdminModel(admin: model.container.admin, personScope: model.container.personScope) }
            // Signed in: read. Lapsed to kept (or out): nothing admin-only
            // stays drawn (R7-APP3-8).
            if live { await zone?.load(viaAct: false) } else { zone?.forget() }
        }
        .alert(
            Text(verbatim: ask?.title ?? ""),
            isPresented: Binding(get: { ask != nil }, set: { shown in if !shown { ask = nil } }),
            presenting: ask
        ) { asked in
            Button(FhAdminWords.cancel, role: .cancel) { ask = nil }
            Button(asked.confirm, role: asked.destructive ? .destructive : nil) {
                ask = nil
                run(asked.work)
            }
        } message: { asked in
            Text(verbatim: asked.body)
        }
        .fileExporter(
            // Dismissed, saved or not: a Save a copy first asks Delete's
            // question again.
            isPresented: Binding(get: { copy != nil }, set: { shown in if !shown { exporterClosed() } }),
            document: copy,
            contentType: .json,
            defaultFilename: copyName
        ) { result in
            switch result {
            case .success: model.showToast(FhAdminWords.saved)
            case .failure: model.showToast(FhAdminWords.notSaved)
            }
            exporterClosed()
        }
    }

    private func exporterClosed() {
        copy = nil
        if let again = askAgain {
            askAgain = nil
            deleting = again
        }
    }

    /// Delete's question: the dashboard's words, Delete, Save a copy first,
    /// cancel.
    private func deleteQuestion(_ zone: FriendHousesAdminModel) -> some View {
        Color.clear
            .frame(width: 0, height: 0)
            .alert(
                Text(verbatim: FhAdminWords.deleteTitle),
                isPresented: Binding(get: { deleting != nil }, set: { shown in if !shown { deleting = nil } }),
                presenting: deleting
            ) { target in
                Button(FhAdminWords.delete, role: .destructive) {
                    deleting = nil
                    run { await zone.deleteConversation(target.house) }
                }
                Button(FhAdminWords.saveFirst) {
                    deleting = nil
                    save(target, zone: zone, thenAskAgain: true)
                }
                Button(FhAdminWords.cancel, role: .cancel) { deleting = nil }
            } message: { target in
                Text(verbatim: FhAdminWords.deleteBody(target.name))
            }
    }

    /// Read the file, then hand it to the exporter.
    private func save(_ target: FhConversationTarget, zone: FriendHousesAdminModel, thenAskAgain: Bool) {
        Task { @MainActor in
            guard let data = await zone.conversationFile(target.house) else { return }
            let name = fhExportName(target.rawName, on: Date())
            copyName = (name as NSString).deletingPathExtension
            askAgain = thenAskAgain ? target : nil
            copy = FhCopyFile(data: data)
        }
    }

    /// Save a copy and Delete for one conversation.
    private func conversationActions(_ target: FhConversationTarget, zone: FriendHousesAdminModel) -> some View {
        HStack(spacing: 8) {
            Button(FhAdminWords.saveCopy) { save(target, zone: zone, thenAskAgain: false) }
                .buttonStyle(InkOutlineButtonStyle())
            Button(FhAdminWords.delete) { deleting = target }
                .buttonStyle(InkOutlineButtonStyle(ink: .errInk))
        }
        .font(.subheadline)
        .disabled(zone.busy)
    }

    @ViewBuilder
    private func content(_ zone: FriendHousesAdminModel) -> some View {
        if !live {
            Button(FhAdminWords.unlock) {
                Task { @MainActor in await zone.load(viaAct: true) }
            }
            .buttonStyle(InkOutlineButtonStyle())
            .disabled(zone.busy)
        }
        if let problem = zone.problem {
            FhProblemLine(text: problem)
        }
        deleteQuestion(zone)
        if let block = blocking {
            FhBlockPanel(name: FhAdminWords.houseName(block.friend.name)) { keep, move in
                blocking = nil
                run { await zone.block(block.friend, keepMessages: keep, newAddress: move, expecting: block.generation) }
            } onCancel: {
                blocking = nil
            }
        }
        if let requests = zone.requests {
            let byFriend = fhConversationsByFriend(zone.friends, zone.conversations)
            card(FhAdminWords.requestsTitle) {
                if requests.isEmpty { FhMutedLine(text: FhAdminWords.noRequests) }
                ForEach(Array(requests.enumerated()), id: \.element.id) { index, r in
                    if index > 0 { Divider() }
                    let opened = zone.generation
                    FhRequestRow(request: r, busy: zone.busy, cap: fhAcceptStop(r, cap: zone.friendCap)) { name in
                        run { await zone.accept(r, name: name, expecting: opened) }
                    } onDecline: {
                        ask = FhAdminAsk(
                            title: FhAdminWords.declineTitle, body: FhAdminWords.declineBody(r),
                            confirm: FhAdminWords.decline, destructive: true
                        ) { await zone.decline(r, expecting: opened) }
                    }
                }
            }
            if let note = zone.closeNote {
                closeNote(note, zone: zone)
            }
            card(FhAdminWords.friendsTitle) {
                if zone.friends.isEmpty { FhMutedLine(text: FhAdminWords.noFriends) }
                let layout = zone.layout
                if let header = layout.header {
                    FhPlainText(text: header, font: .subheadline, weight: .semibold)
                        .accessibilityAddTraits(.isHeader)
                    if let full = layout.fullLine { FhMutedLine(text: full) }
                    if let none = layout.noneYet { FhMutedLine(text: none) }
                    friendRows(layout.closeFriends, zone: zone, withMessages: byFriend.withMessages)
                    if let others = layout.friendsHeader {
                        FhPlainText(text: others, font: .subheadline, weight: .semibold)
                            .accessibilityAddTraits(.isHeader)
                    }
                    friendRows(layout.others, zone: zone, withMessages: byFriend.withMessages)
                } else {
                    friendRows(layout.others, zone: zone, withMessages: byFriend.withMessages)
                }
            }
            if !byFriend.former.isEmpty {
                card(FhAdminWords.formerTitle) {
                    FhMutedLine(text: FhAdminWords.formerSub)
                    ForEach(Array(byFriend.former.enumerated()), id: \.element.house) { index, c in
                        if index > 0 { Divider() }
                        let target = FhConversationTarget(house: c.house, rawName: c.name)
                        VStack(alignment: .leading, spacing: 6) {
                            FhPlainText(text: target.name)
                            conversationActions(target, zone: zone)
                        }
                    }
                }
            }
            if !zone.blocked.isEmpty {
                card(FhAdminWords.blockedTitle) {
                    ForEach(Array(zone.blocked.enumerated()), id: \.element.house) { index, b in
                        if index > 0 { Divider() }
                        blockedRow(b, zone: zone)
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func friendRows(_ list: [FhFriend], zone: FriendHousesAdminModel, withMessages: Set<String>) -> some View {
        ForEach(Array(list.enumerated()), id: \.element.id) { index, f in
            if index > 0 { Divider() }
            friendRow(f, zone: zone)
            if withMessages.contains(f.house) {
                conversationActions(FhConversationTarget(house: f.house, rawName: f.name), zone: zone)
            }
        }
    }

    /// The one-time note about the close friends picked on upgrade.
    private func closeNote(_ note: String, zone: FriendHousesAdminModel) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            FhPlainText(text: note, font: .footnote)
            Button(FhCloseWords.gotIt) {
                Task { @MainActor in await zone.dismissCloseNote() }
            }
            .buttonStyle(InkOutlineButtonStyle(ink: .primary))
            .disabled(zone.busy)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(Color.brand.opacity(0.08), in: RoundedRectangle(cornerRadius: 10))
    }

    /// A friend's presence line. Pressing it looks at that house once (a
    /// friend who isn't close); a close friend's line is just said.
    @ViewBuilder
    private func presence(_ f: FhFriend, zone: FriendHousesAdminModel) -> some View {
        let now = Int64((Date().timeIntervalSince1970 * 1000).rounded())
        if let line = fhPresenceLine(f, check: zone.checks[f.id], nowMs: now) {
            if zone.layout.canCheck(f) {
                Button { zone.startCheck(f) } label: {
                    FhPlainText(text: line, font: .footnote, colour: Color.fgMuted)
                        .frame(minHeight: 44, alignment: .leading)
                }
                .buttonStyle(.plain)
                .accessibilityLabel(Text(verbatim: FhCloseWords.checkNow(FhAdminWords.houseName(f.name))))
            } else {
                FhMutedLine(text: line)
            }
        }
    }

    private func card<Content: View>(_ title: String, @ViewBuilder _ rows: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            FhPlainText(text: title, font: .headline)
                .accessibilityAddTraits(.isHeader)
            rows()
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(14)
        .background(.quaternary.opacity(0.3), in: RoundedRectangle(cornerRadius: 12))
    }

    @ViewBuilder
    private func friendRow(_ f: FhFriend, zone: FriendHousesAdminModel) -> some View {
        let name = FhAdminWords.houseName(f.name)
        let opened = zone.generation
        VStack(alignment: .leading, spacing: 6) {
            FhRowOrColumn {
                FhPlainText(text: name)
                    .frame(maxWidth: .infinity, alignment: .leading)
            } trailing: {
                HStack(spacing: 8) {
                    Button(FhAdminWords.remove) {
                        ask = FhAdminAsk(
                            title: FhAdminWords.removeTitle(name), body: FhAdminWords.removeBody,
                            confirm: FhAdminWords.remove, destructive: true
                        ) { await zone.remove(f, expecting: opened) }
                    }
                    .buttonStyle(InkOutlineButtonStyle(ink: .primary))
                    Button(FhAdminWords.block) { blocking = (blocking?.friend == f) ? nil : (f, opened) }
                        .buttonStyle(InkOutlineButtonStyle(ink: .errInk))
                }
                .disabled(zone.busy)
            }
            presence(f, zone: zone)
            if let line = FhAdminWords.unconfirmedLine(f) {
                FhMutedLine(text: line)
            }
            if let label = zone.layout.toggle(for: f) {
                Button(label) {
                    run { await zone.setClose(f, close: !f.close) }
                }
                .buttonStyle(InkOutlineButtonStyle(ink: .primary))
                .font(.subheadline)
                .disabled(zone.busy)
            }
        }
    }

    private func blockedRow(_ b: FhBlockedHouse, zone: FriendHousesAdminModel) -> some View {
        let name = FhAdminWords.houseName(b.name)
        let opened = zone.generation
        return FhRowOrColumn {
            FhPlainText(text: name)
                .frame(maxWidth: .infinity, alignment: .leading)
        } trailing: {
            Button(FhAdminWords.unblock) {
                ask = FhAdminAsk(
                    title: FhAdminWords.unblockTitle(name), body: FhAdminWords.unblockBody(name),
                    confirm: FhAdminWords.unblock, destructive: false
                ) { await zone.unblock(b, expecting: opened) }
            }
            .buttonStyle(InkOutlineButtonStyle(ink: .primary))
            .disabled(zone.busy)
        }
    }

    /// One change; its toast is the shell's, and the household tabs read
    /// again after it.
    private func run(_ work: @escaping @MainActor () async -> String?) {
        Task { @MainActor in
            if let said = await work() {
                model.showToast(said)
                onChanged()
            }
        }
    }
}

/// A question asked before a change: decline, remove, unblock.
struct FhAdminAsk {
    let title: String
    let body: String
    let confirm: String
    let destructive: Bool
    let work: @MainActor () async -> String?
}

/// One request: waiting here (the name this house calls them, accept or
/// decline), accepted (telling them now), or ours (its state).
struct FhRequestRow: View {

    let request: FhRequest
    let busy: Bool
    /// At the friend cap: this says so where accepting would be.
    var cap: String?
    let onAccept: (String) -> Void
    let onDecline: () -> Void

    @State private var name: String?

    private var typed: String { name ?? String((request.theirName ?? "").prefix(60)) }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if request.waitingHere {
                FhPlainText(text: FhAdminWords.incoming(request))
                if let again = FhAdminWords.againLine(request) {
                    FhMutedLine(text: again)
                }
                if let code = request.code {
                    FhMutedLine(text: FhAdminWords.code(code))
                }
                if let cap {
                    FhMutedLine(text: cap)
                } else {
                    TextField(FhAdminWords.nameField, text: Binding(
                        get: { typed },
                        set: { name = String($0.prefix(60)) }
                    ))
                    .textFieldStyle(.roundedBorder)
                    .disabled(busy)
                    .accessibilityLabel(Text(verbatim: FhAdminWords.nameField))
                }
                HStack(spacing: 8) {
                    if cap == nil {
                        Button(FhAdminWords.accept) { onAccept(typed) }
                            .buttonStyle(BrandFillButtonStyle())
                            .disabled(busy || typed.trimmingCharacters(in: .whitespaces).isEmpty)
                    }
                    Button(FhAdminWords.decline, action: onDecline)
                        .buttonStyle(InkOutlineButtonStyle(ink: .primary))
                        .disabled(busy)
                }
            } else if request.direction == "in" {
                FhMutedLine(text: FhAdminWords.accepted(request))
            } else {
                FhMutedLine(text: FhAdminWords.outgoing(request))
                if let error = FhAdminWords.outgoingError(request) {
                    FhPlainText(text: error, font: .footnote, colour: Color.fgMuted)
                }
            }
        }
        .padding(.vertical, 4)
    }
}

/// Block's two questions, both on by default as the dashboard's: keep the
/// messages, and move this house to a new private address.
struct FhBlockPanel: View {

    let name: String
    let onBlock: (_ keepMessages: Bool, _ newAddress: Bool) -> Void
    let onCancel: () -> Void

    @State private var keep = true
    @State private var move = true

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            FhPlainText(text: FhAdminWords.blockTitle(name), font: .subheadline, weight: .semibold)
            FhMutedLine(text: FhAdminWords.blockBody(name))
            Toggle(isOn: $keep) { FhPlainText(text: FhAdminWords.keepMessages, font: .footnote) }
                .frame(minHeight: 44)
            Toggle(isOn: $move) { FhPlainText(text: FhAdminWords.newAddress, font: .footnote) }
                .frame(minHeight: 44)
            HStack(spacing: 8) {
                Button(FhAdminWords.block) { onBlock(keep, move) }
                    .buttonStyle(DangerFillButtonStyle())
                Button(FhAdminWords.cancel, action: onCancel)
                    .buttonStyle(InkOutlineButtonStyle(ink: .primary))
            }
        }
        .padding(12)
        .background(Color.brand.opacity(0.08), in: RoundedRectangle(cornerRadius: 10))
    }
}

/// One conversation an admin can save or delete: its house key, and the name
/// this house calls them (from another house: shown only as plain text).
struct FhConversationTarget: Equatable {
    let house: String
    let rawName: String?

    var name: String { FhAdminWords.houseName(rawName) }
}

/// The saved copy, as the server sent it, for the system's file exporter.
struct FhCopyFile: FileDocument {

    static let readableContentTypes: [UTType] = [.json]

    let data: Data

    init(data: Data) { self.data = data }

    init(configuration: ReadConfiguration) throws {
        data = configuration.file.regularFileContents ?? Data()
    }

    func fileWrapper(configuration: WriteConfiguration) throws -> FileWrapper {
        FileWrapper(regularFileWithContents: data)
    }
}
