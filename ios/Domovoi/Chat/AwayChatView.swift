import DomovoiKit
import PhotosUI
import SwiftUI
import UIKit

/// Chat from away (1.5.0): the house's chats over Tor while the phone is off
/// the home network, opened from the phone's own shell when the house is out
/// of reach and this phone has away chat set up.
///
/// **The same model as the home chat** (``ChatModel``), on its away path
/// (``ChatModel/useAway(_:)``), the same rows (``ChatRowView``) and the same
/// bubbles (``ChatBubbleView``): what differs is what the five away requests
/// can do. The header carries a small "Away" marker and the connection's
/// state in the shared words ("Connecting to your house…", "Can't reach your
/// house." and the rest, ``AwayStrings``). There is no search, no rename,
/// archive or delete, no retry and no video; a picture can be sent (shrunk
/// and stripped on the phone, ``AwayPicture``), and one this phone doesn't
/// hold is a placeholder, because pictures aren't downloadable away (v1).
///
/// The Tor engine runs while this screen is on (``AwayChatController``):
/// `onAppear` and `onDisappear` are its two hooks, and the shell's scene
/// phase is the third.
struct AwayChatView: View {

    let model: ShellModel
    let onBack: () -> Void
    /// Opened from the home chat list's "Not sent" line, while the phone is at
    /// home: this conversation only, over the away link (the same client ids
    /// and the house's 24-hour memory of them as away), never the away list.
    /// Back returns to the home list.
    var atHomeOpening: AwayUnsentChat?

    @State private var chat: ChatModel?
    /// The device id the models below were built for (``ShellModel/watchedDeviceID``): the id is per
    /// house, and a fresh start gives a new one, so a model built under the old one is dropped.
    @State private var devicesBuiltFor: String?
    /// The line to open once the link is up (at home only).
    @State private var opening: AwayUnsentChat?
    /// At home: the conversation has been open (so its closing, by a wipe or a
    /// change of person, ends this screen).
    @State private var wasOpen = false
    @State private var typed = ""
    /// The composer's focus, so a send or a tap on the conversation can close the keyboard.
    @FocusState private var composerFocused: Bool
    /// One details sheet for the conversation (see ``ChatConversationView``).
    @State private var detailsTarget: ChatMessageDetailsTarget?
    @State private var picture: AwayPicture?
    @State private var photoItem: PhotosPickerItem?
    @State private var pickingPhoto = false
    @State private var preparing = false
    /// The not-sent message the person asked to delete (asked first).
    @State private var deleting: ChatLiveMessage?
    /// Away chat looks again by itself (``ChatModel/awayTrigger(_:headerFailed:)``)
    /// when the network comes back, the app becomes active or this screen
    /// appears. The path monitor runs only while this screen is on and the app
    /// is active; nothing here runs in the background.
    @State private var pathWatch = AwayPathWatch()
    @Environment(\.scenePhase) private var scenePhase
    @Environment(AwayCallsModel.self) private var awayCalls: AwayCallsModel?
    @Environment(\.dynamicTypeSize) private var type
    @State private var callWhy: String?
    @State private var pickingRoom = false

    private var controller: AwayChatController { model.away.controller }

    var body: some View {
        VStack(spacing: 0) {
            header
            Divider()
            if controller.lapsed {
                // The keys are gone: the stage says so (a saved note), and
                // there is no chat to show.
                ScrollView { stagePanel(chat, full: true) }
            } else if let chat {
                if chat.conversationOpen {
                    conversation(chat)
                } else if atHomeOpening != nil {
                    // Waiting for the link (or for the chat to open): never the list.
                    ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    list(chat)
                }
            } else {
                ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .background(Color(uiColor: .systemBackground))
        .task(id: model.watchedDeviceID) {
            if DeviceIDWatch.moved(builtFor: devicesBuiltFor, to: model.deviceID) {
                chat?.stop()
                chat = nil
                devicesBuiltFor = model.deviceID
            }
            if chat == nil {
                let made = ChatModel(in: model.container, deviceID: model.deviceID,
                                     privateNote: ChatPrivateNoteBook.forApp())
                made.awayAnswered = { [weak controller] error in
                    if error == nil { controller?.linkAnswered() }
                }
                chat = made
                // `chat = nil` then `chat = made` is one step, so the
                // `chat == nil` watcher below never sees it: follow now.
                followLink()
            }
        }
        .onChange(of: model.admin.state) { _, _ in chat?.adminMoved() }
        .onAppear {
            if let atHomeOpening {
                opening = atHomeOpening
                controller.chatOpenedForUnsentAtHome()
            } else {
                controller.chatOpened()
            }
            followLink()
            watchPath()
            recheck(.appeared)
        }
        .onDisappear {
            pathWatch.stop()
            controller.chatClosed()
            awayCalls?.noteReach(.unknown)
            chat?.stop()
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active {
                watchPath()
                recheck(.activation)
            } else {
                pathWatch.stop()
            }
        }
        .onChange(of: chat == nil) { _, _ in followLink() }
        .onChange(of: controller.linkEpoch) { _, _ in
            // A new session (the engine started again): the chat follows it.
            followLink()
        }
        // The asking device changed (``PersonScope``): the words and the
        // picture held for the next send were for the old one.
        .onChange(of: chat?.conversationOpen) { _, open in
            guard atHomeOpening != nil else { return }
            if open == true { wasOpen = true } else if wasOpen { onBack() }
        }
        .onChange(of: chat?.identityTick) { _, _ in
            if atHomeOpening != nil { onBack() }
            typed = ""
            picture = nil
            photoItem = nil
        }
        .onChange(of: chat?.toast) { _, said in
            guard let said else { return }
            model.showToast(said)
            chat?.setToast(nil)
        }
    }

    /// The chat follows the engine's link; at home, the first link opens the
    /// line that was tapped (nothing is sent by that).
    private func followLink() {
        guard let chat, let link = controller.link else { return }
        chat.useAway(link)
        if let line = opening {
            opening = nil
            chat.openUnsent(line)
        }
    }

    // MARK: - looking again

    private var headerFailed: Bool {
        if case .failed = controller.phase { return true }
        return false
    }

    private func recheck(_ trigger: AwayRecheck.Trigger) {
        guard controller.link != nil else { return }
        chat?.awayTrigger(trigger, headerFailed: headerFailed)
    }

    private func watchPath() {
        guard scenePhase == .active else { return }
        pathWatch.start { recheck(.pathReturn) }
    }

    // MARK: - the stage

    /// Away chat's state as the house stage says it (``ChatStatusMap``): the
    /// link, the saved note (a goodbye, or the house's last word, kept after
    /// the link ends), a waiting message and whether the newest reply is
    /// already on screen.
    private func chatStatus(_ chat: ChatModel?) -> ChatStatus {
        let messages = chat?.transcript.messages ?? []
        let waiting = messages.filter(\.waiting).count
        let last = messages.last
        return ChatStatusMap.status(ChatStatusInput(
            link: StageLink(controller.phase),
            note: model.away.savedNote,
            waiting: chat?.awayReconnecting == true ? waiting : 0,
            goodbye: controller.goodbye,
            answered: ChatStatusMap.isAnswered(lastRole: last?.role, content: last?.content ?? "", pending: last?.pending ?? false),
            line: nil,
            failedUnderMessage: last?.notSent != nil
        ))
    }

    /// The stage: the whole picture when `full`, else a strip above what is on
    /// screen. "Try now" is one read-only request, never a message.
    @ViewBuilder private func stagePanel(_ chat: ChatModel?, full: Bool) -> some View {
        let waiting = chat?.transcript.messages.filter(\.waiting) ?? []
        ChatStagePanel(
            state: controller.stageState,
            status: chatStatus(chat),
            secondsLeft: controller.secondsLeft,
            full: full,
            onTryNow: chat.flatMap { chat in chat.canTryNow ? { await chat.awayTryNow() } : nil },
            onDontSend: waiting.count == 1 ? { if let m = waiting.first { chat?.deleteWaiting(m) } } : nil
        )
        .padding(.horizontal, 12)
    }

    // MARK: - the header

    @ViewBuilder private var reachMark: some View {
        // Green only with proof the house was there lately; looked at again
        // every 5 s while on screen, so it ages out with nothing else happening.
        TimelineView(.periodic(from: .now, by: 5)) { _ in
            let link = StageLink(controller.phase)
            let reach = awayCalls?.awayReach(controller.phase) ?? AwayReach(controller.phase, listenAnswered: false, expectsListen: false)
            if let shown = HeaderReach.of(reach: reach, link: link, fresh: controller.proofFresh) {
                let wide = UIScreen.main.bounds.width >= 420 && type < .accessibility1
                Button { model.showToast(shown.words) } label: {
                    StageBadgeChip(badge: shown.badge, tone: shown.tone, word: wide ? shown.words : nil)
                        .frame(minWidth: 44, minHeight: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(shown.words)
                .accessibilityHint("Says what this means")
            }
        }
    }

    @ViewBuilder private var callButton: some View {
        if let calls = awayCalls, calls.showsCallButton {
            Button {
                if let why = calls.whyNotCall { callWhy = why } else { pickingRoom = true }
            } label: {
                Label(AwayCallStrings.call, systemImage: "phone.fill")
                    .font(.footnote.weight(.semibold))
                    .frame(minHeight: 44)
                    .contentShape(Rectangle())
            }
            .accessibilityHint("Calls a room, or says why it can't")
            .confirmationDialog(AwayCallStrings.callARoom, isPresented: $pickingRoom, titleVisibility: .visible) {
                ForEach(calls.rooms) { room in
                    Button(room.label) { Task { await calls.dial(room) } }
                }
            }
            .sheet(isPresented: Binding(get: { callWhy != nil }, set: { if !$0 { callWhy = nil } })) {
                if let why = callWhy { CallWhySheet(why: why) }
            }
        }
    }

    private func renoteReach() {
        awayCalls?.noteReach(awayCalls?.awayReach(controller.phase) ?? .unknown)
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 8) {
                Button {
                    if atHomeOpening != nil { onBack() }
                    else if let chat, chat.conversationOpen { chat.closeChat() } else { onBack() }
                } label: {
                    Image(systemName: "chevron.left")
                        .frame(minWidth: 44, minHeight: 44)
                        .contentShape(Rectangle())
                }
                .accessibilityLabel(ShellStrings.back)
                Text(chat?.conversationOpen == true ? (chat?.openTitle ?? ChatStrings.title) : ChatStrings.title)
                    .font(.headline)
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityAddTraits(.isHeader)
                Text(AwayStrings.marker)
                    .font(.caption2.weight(.semibold))
                    .padding(.horizontal, 6)
                    .padding(.vertical, 2)
                    .background(Capsule().fill(Color.fgMuted.opacity(0.16)))
                    .accessibilityLabel(AwayStrings.markerLabel)
                Spacer(minLength: 0)
                reachMark
                callButton
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 6)
        // Said again whenever either input moves: the link's phase, or the
        // house's answer to the calls listen.
        .onChange(of: controller.phase, initial: true) { _, _ in renoteReach() }
        .onChange(of: awayCalls?.listenAudio) { _, _ in renoteReach() }
        // The calls model threw its noted reach away (a house switch, a new
        // link): the live phase is said again, in whatever order those came.
        .onChange(of: awayCalls?.reachResets) { _, _ in renoteReach() }
        .onChange(of: controller.linkEpoch) { _, _ in renoteReach() }
    }

    private func note(_ line: String) -> some View {
        Text(line)
            .font(.subheadline)
            .fixedSize(horizontal: false, vertical: true)
            .padding(24)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
    }

    // MARK: - the list

    private func list(_ chat: ChatModel) -> some View {
        // Nothing to list yet: the whole stage; chats on screen: a strip above
        // them. The empty-state words wait while a stage is saying something.
        let nothing: Bool = {
            if case .rows = chat.content { return false }
            return chat.unsentChats.isEmpty
        }()
        let staged = chatStatus(chat).view != nil
        return VStack(spacing: 0) {
            stagePanel(chat, full: nothing)
            chatList(chat, hideEmptyWords: staged)
        }
    }

    private func chatList(_ chat: ChatModel, hideEmptyWords: Bool) -> some View {
        List {
            Button {
                chat.startNewChat()
            } label: {
                Label(ChatStrings.newChat, systemImage: "plus.bubble")
                    .font(.headline)
                    .frame(minHeight: 44)
            }
            .buttonStyle(.plain)
            // Turning it off from here sends away.leave (§4.7), as Android's
            // list offers it.
            if model.away.enrolled {
                Button {
                    Task {
                        await model.away.turnOff()
                        model.showToast(model.away.enrolled ? (model.away.line ?? AwayStrings.leaveKept)
                                                            : AwayStrings.turnedOff)
                    }
                } label: {
                    Label(AwayStrings.turnOffFromAway, systemImage: "wifi.slash")
                        .font(.subheadline)
                        .frame(minHeight: 44)
                }
                .buttonStyle(.plain)
                .disabled(model.away.busy)
            }
            unsentLines(chat)
            if let line = chat.savedCopyLine(linkUp: controller.phase == .ready) {
                Text(line)
                    .font(.caption)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            switch chat.content {
            case .waiting:
                EmptyView()
            case .empty(let line, _):
                if !hideEmptyWords { Text(line).font(.subheadline).fixedSize(horizontal: false, vertical: true) }
            case .rows(let rows):
                ForEach(rows) { row in ChatRowView(row: row, chat: chat) }
            }
        }
        .listStyle(.plain)
        .refreshable { chat.start() }
    }

    /// One line per chat with messages that never reached the house, kept on
    /// this phone, and where they are and for how long. Tapping one opens
    /// that chat; nothing is sent by that.
    @ViewBuilder
    private func unsentLines(_ chat: ChatModel) -> some View {
        if !chat.unsentChats.isEmpty {
            ForEach(chat.unsentChats) { unsent in
                Button {
                    chat.openUnsent(unsent)
                } label: {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(AwayStrings.unsentLine(count: unsent.count, title: unsent.title))
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(Color.errInk)
                        Text(unsent.preview)
                            .font(.caption)
                            .foregroundStyle(Color.fgMuted)
                            .lineLimit(1)
                    }
                    .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityElement(children: .combine)
            }
            Text(model.away.enrolled ? AwayStrings.unsentHint : AwayStrings.unsentNotSetUpHint)
                .font(.caption)
                .foregroundStyle(Color.fgMuted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    // MARK: - the conversation

    private func conversation(_ chat: ChatModel) -> some View {
        VStack(spacing: 0) {
            if let notice = chat.aiOffNotice { ChatAiOffNotice(text: notice) }
            stagePanel(chat, full: chat.transcript.messages.isEmpty)
            if let line = chat.savedChatLine {
                Text(line)
                    .font(.caption)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 12)
            }
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 8) {
                        let messages = Array(chat.transcript.drawn)
                        ForEach(Array(messages.enumerated()), id: \.element.ordinal) { index, message in
                            VStack(alignment: message.role == "user" ? .trailing : .leading, spacing: 4) {
                                pictures(message, chat)
                                ChatBubbleView(
                                    message: message,
                                    chat: chat,
                                    more: nil,
                                    isLastRow: index == messages.count - 1,
                                    actions: ChatMoreRowActions(source: { _ in }, draft: { _, _ in }, report: { _ in }),
                                    onDetails: { shown in
                                        detailsTarget = ChatMessageDetailsTarget(
                                            id: shown.ordinal,
                                            rows: ChatMessageDetails.rows(for: shown, threadID: chat.openThread)
                                        )
                                    }
                                )
                                if message.waiting { waiting(message, chat) }
                                // The saved copy couldn't be made (or the picture's): said under it.
                                if message.notSent == nil, let note = chat.awayNote(for: message) {
                                    Text(note)
                                        .font(.caption)
                                        .foregroundStyle(Color.fgMuted)
                                        .fixedSize(horizontal: false, vertical: true)
                                }
                                if let why = message.notSent { notSent(why, message, chat) }
                            }
                            .frame(maxWidth: .infinity, alignment: message.role == "user" ? .trailing : .leading)
                            .id(message.ordinal)
                        }
                        // A zero-height foot: `anchor: .bottom` on it is the end of
                        // the content even when the last reply is taller than the
                        // screen.
                        Color.clear.frame(height: 1).id("away-chat-foot")
                    }
                    .padding(12)
                }
                .scrollDismissesKeyboard(.immediately)
                // A tap on the conversation, outside the field, closes the
                // keyboard too. `simultaneousGesture` so the rows' own
                // buttons still get their taps.
                .simultaneousGesture(TapGesture().onEnded { composerFocused = false })
                // Every new row, a growing reply, a thread opened or returned
                // to (``ChatTranscript/followKey``).
                .onChange(of: chat.transcript.followKey) { _, _ in follow(proxy) }
                .onAppear { follow(proxy) }
                // The keyboard coming up shrinks the viewport: the newest
                // item stays in view.
                .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardDidShowNotification)) { _ in
                    follow(proxy)
                }
            }
            if chat.sendAllCount >= 2 {
                Button(AwayStrings.sendAll(chat.sendAllCount)) { chat.sendAll() }
                    .font(.subheadline.weight(.semibold))
                    .frame(minHeight: 44)
                    .disabled(!chat.canSend)
            }
            composer(chat)
        }
        .sheet(item: $detailsTarget) { target in
            ChatMessageDetailsSheet(rows: target.rows)
        }
        .confirmationDialog(AwayStrings.deleteUnsentTitle, isPresented: Binding(
            get: { deleting != nil }, set: { if !$0 { deleting = nil } }
        ), titleVisibility: .visible) {
            Button(AwayStrings.deleteUnsent, role: .destructive) {
                if let deleting { chat.deleteUnsent(deleting) }
                deleting = nil
            }
            Button("Cancel", role: .cancel) { deleting = nil }
        } message: {
            Text(AwayStrings.deleteUnsentBody)
        }
    }

    /// Scroll to the end of the conversation, after the layout has settled.
    private func follow(_ proxy: ScrollViewProxy) {
        guard chat?.transcript.messages.isEmpty == false else { return }
        DispatchQueue.main.async { proxy.scrollTo("away-chat-foot", anchor: .bottom) }
    }

    /// Under a message still being sent while the house can't be reached:
    /// "Sending…", and the way to take it back.
    private func waiting(_ message: ChatLiveMessage, _ chat: ChatModel) -> some View {
        HStack(spacing: 12) {
            Text(AwayStrings.sending)
                .font(.caption)
                .foregroundStyle(Color.fgMuted)
            Button(AwayStrings.dontSend) { chat.deleteWaiting(message) }
                .font(.caption.weight(.semibold))
                .frame(minHeight: 44)
        }
        .accessibilityElement(children: .combine)
    }

    /// Directly under a message that never reached the house (core-0098):
    /// why, the headline ("Not sent", "May have been sent. Tap to retry", or
    /// "May already be in the chat…"), then "Send now" (the same message again,
    /// with the same `client_id`) and "Delete" (asked first). Nothing here is
    /// sent but by the person's tap.
    @ViewBuilder
    private func notSent(_ why: String, _ message: ChatLiveMessage, _ chat: ChatModel) -> some View {
        VStack(alignment: .trailing, spacing: 2) {
            if !why.isEmpty {
                Text(why)
                    .font(.caption)
                    .foregroundStyle(Color.errInk)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if message.notSentRetryable {
                Text(chat.unsentHeadline(message))
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Color.errInk)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let note = chat.awayNote(for: message) {
                Text(note)
                    .font(.caption)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack(spacing: 16) {
                if message.notSentRetryable {
                    Button {
                        chat.retryUnsent(message)
                    } label: {
                        Label(AwayStrings.sendNow, systemImage: "arrow.clockwise")
                            .font(.caption.weight(.semibold))
                            .frame(minHeight: 44)
                    }
                    .buttonStyle(.plain)
                    .disabled(!chat.canSend)
                }
                Button(AwayStrings.deleteUnsent, role: .destructive) { deleting = message }
                    .font(.caption.weight(.semibold))
                    .frame(minHeight: 44)
            }
        }
    }

    /// A picture this phone sent (it holds the bytes) or a placeholder.
    @ViewBuilder
    private func pictures(_ message: ChatLiveMessage, _ chat: ChatModel) -> some View {
        if message.pictures > 0 {
            if let id = message.id, let data = chat.awayPictures[id], let image = UIImage(data: data) {
                Image(uiImage: image)
                    .resizable()
                    .scaledToFit()
                    .frame(maxWidth: 220, maxHeight: 220)
                    .clipShape(RoundedRectangle(cornerRadius: 10))
                    .accessibilityLabel(AwayStrings.pictureAttached)
            } else if message.id == nil {
                Label(AwayStrings.pictureAttached, systemImage: "photo")
                    .font(.caption)
                    .foregroundStyle(Color.fgMuted)
            } else {
                ForEach(0..<message.pictures, id: \.self) { _ in
                    Label(AwayStrings.pictureNotHere, systemImage: "photo")
                        .font(.caption)
                        .foregroundStyle(Color.fgMuted)
                        .padding(8)
                        .background(RoundedRectangle(cornerRadius: 10).fill(Color.fgMuted.opacity(0.08)))
                }
            }
        }
    }

    // MARK: - the composer

    @ViewBuilder
    private func composer(_ chat: ChatModel) -> some View {
        if chat.composerOffered && !controller.lapsed {
            VStack(alignment: .leading, spacing: 6) {
                if picture != nil || preparing {
                    HStack(spacing: 8) {
                        if preparing { ProgressView() }
                        Label(AwayStrings.pictureAttached, systemImage: "photo").font(.caption)
                        Spacer(minLength: 0)
                        if picture != nil {
                            Button(AwayStrings.removePicture) { picture = nil }
                                .font(.caption)
                                .frame(minHeight: 44)
                        }
                    }
                }
                HStack(spacing: 8) {
                    // A picture is for the model: not while AI is off.
                    if chat.modelControlsOffered {
                        Button {
                            pickingPhoto = true
                        } label: {
                            Image(systemName: "photo.badge.plus")
                                .frame(minWidth: 44, minHeight: 44)
                                .contentShape(Rectangle())
                        }
                        .accessibilityLabel(AwayStrings.attachPicture)
                        .disabled(chat.sending || preparing)
                    }
                    TextField(ChatStrings.composerHint, text: $typed, axis: .vertical)
                        .focused($composerFocused)
                        .textFieldStyle(.roundedBorder)
                        .lineLimit(1...5)
                        .accessibilityLabel(ChatStrings.composerHint)
                    if chat.canCancelAwayReply {
                        Button(AwayStrings.stop) { chat.cancelAwayReply() }
                            .frame(minHeight: 44)
                    } else {
                        Button {
                            if chat.send(typed, picture: picture) {
                                typed = ""
                                picture = nil
                                // The keyboard goes with the send, so the reply
                                // can be read (finding 9).
                                composerFocused = false
                            }
                        } label: {
                            Image(systemName: "arrow.up.circle.fill")
                                .font(.title2)
                                .frame(minWidth: 44, minHeight: 44)
                        }
                        .accessibilityLabel(ChatStrings.send)
                        .disabled(!chat.canSend || preparing
                                  || (typed.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && picture == nil))
                    }
                }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .photosPicker(isPresented: $pickingPhoto, selection: $photoItem, matching: .images)
            .onChange(of: photoItem) { _, item in
                guard let item else { return }
                photoItem = nil
                preparing = true
                Task {
                    let data = try? await item.loadTransferable(type: Data.self)
                    let ready = await Task.detached { data.flatMap { AwayPicture.prepare($0) } }.value
                    preparing = false
                    if let ready {
                        picture = ready
                    } else {
                        model.showToast(AwayStrings.pictureFailed)
                    }
                }
            }
        }
    }
}

/// The way into away chat from the phone's own shell: shown while the house
/// is out of reach and this phone has away chat set up (or the house said it
/// isn't any more, which the screen then says).
struct AwayChatEntry: View {
    let onOpen: () -> Void

    var body: some View {
        Button(action: onOpen) {
            HStack(spacing: 10) {
                Image(systemName: "bubble.left.and.bubble.right")
                Text(AwayStrings.openAwayChat)
                    .font(.subheadline.weight(.semibold))
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
                Image(systemName: "chevron.right").font(.caption).foregroundStyle(Color.fgMuted)
            }
            .padding(.horizontal, 16)
            .frame(minHeight: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}
