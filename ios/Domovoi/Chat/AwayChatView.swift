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

    @State private var chat: ChatModel?
    @State private var typed = ""
    @State private var picture: AwayPicture?
    @State private var photoItem: PhotosPickerItem?
    @State private var pickingPhoto = false
    @State private var preparing = false
    /// Away chat looks again by itself (``ChatModel/awayTrigger(_:headerFailed:)``)
    /// when the network comes back, the app becomes active or this screen
    /// appears. The path monitor runs only while this screen is on and the app
    /// is active; nothing here runs in the background.
    @State private var pathWatch = AwayPathWatch()
    @Environment(\.scenePhase) private var scenePhase

    private var controller: AwayChatController { model.away.controller }

    var body: some View {
        VStack(spacing: 0) {
            header
            Divider()
            if controller.lapsed {
                note(AwayStrings.setUpAgainAtHome)
            } else if let chat {
                if chat.conversationOpen {
                    conversation(chat)
                } else {
                    list(chat)
                }
            } else {
                ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .background(Color(uiColor: .systemBackground))
        .task {
            if chat == nil {
                let made = ChatModel(in: model.container, deviceID: model.deviceID,
                                     privateNote: ChatPrivateNoteBook.forApp())
                made.awayAnswered = { [weak controller] error in
                    if error == nil { controller?.linkAnswered() }
                }
                chat = made
            }
        }
        .onAppear {
            controller.chatOpened()
            if let link = controller.link { chat?.useAway(link) }
            watchPath()
            recheck(.appeared)
        }
        .onDisappear {
            pathWatch.stop()
            controller.chatClosed()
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
        .onChange(of: chat == nil) { _, _ in
            if let link = controller.link { chat?.useAway(link) }
        }
        .onChange(of: controller.linkEpoch) { _, _ in
            // A new session (the engine started again): the chat follows it.
            if let link = controller.link { chat?.useAway(link) }
        }
        // The asking device changed (``PersonScope``): the words and the
        // picture held for the next send were for the old one.
        .onChange(of: chat?.identityTick) { _, _ in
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

    // MARK: - the header

    private var phaseLine: String? {
        switch controller.phase {
        case .connecting: return AwayStrings.connecting
        case .gettingReady: return controller.gettingReadyLine
        case .failed(let line): return line
        case .off, .ready: return nil
        }
    }

    @ViewBuilder private var phaseText: some View {
        if let line = phaseLine {
            Text(line)
                .font(.footnote)
                .foregroundStyle(Color.fgMuted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 8) {
                Button {
                    if let chat, chat.conversationOpen { chat.closeChat() } else { onBack() }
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
            }
            if let line = chat?.awayReconnectingLine {
                // A message is waiting for the house: it may be restarting.
                Text(line)
                    .font(.footnote)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if controller.phase == .gettingReady, controller.readyBy != nil {
                // The house's countdown (core-0107), a second at a time.
                TimelineView(.periodic(from: .now, by: 1)) { _ in phaseText }
            } else {
                phaseText
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 6)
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
            switch chat.content {
            case .waiting:
                EmptyView()
            case .empty(let line, _):
                Text(line).font(.subheadline).fixedSize(horizontal: false, vertical: true)
            case .rows(let rows):
                ForEach(rows) { row in ChatRowView(row: row, chat: chat) }
            }
        }
        .listStyle(.plain)
        .refreshable { chat.start() }
    }

    // MARK: - the conversation

    private func conversation(_ chat: ChatModel) -> some View {
        VStack(spacing: 0) {
            if let notice = chat.aiOffNotice { ChatAiOffNotice(text: notice) }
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
                                    actions: ChatMoreRowActions(source: { _ in }, draft: { _, _ in }, report: { _ in })
                                )
                                if message.waiting { waiting(message, chat) }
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
            composer(chat)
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
    /// why, and, where sending it again could work, "Not sent. Tap to
    /// retry", which sends it again with the same `client_id`.
    @ViewBuilder
    private func notSent(_ why: String, _ message: ChatLiveMessage, _ chat: ChatModel) -> some View {
        if message.notSentRetryable {
            Button {
                chat.retryUnsent(message)
            } label: {
                VStack(alignment: .trailing, spacing: 2) {
                    if !why.isEmpty {
                        Text(why)
                            .font(.caption)
                            .foregroundStyle(Color.errInk)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    Label(message.mayHaveBeenSent ? AwayStrings.mayHaveBeenSent : AwayStrings.notSent,
                          systemImage: "arrow.clockwise")
                        .font(.caption.weight(.semibold))
                }
                .frame(minHeight: 44)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(!chat.canSend)
            .accessibilityElement(children: .combine)
        } else {
            Text(why)
                .font(.caption)
                .foregroundStyle(Color.errInk)
                .fixedSize(horizontal: false, vertical: true)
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
