import DomovoiKit
import SwiftUI

/// What a room card needs to offer Join: the phone's one
/// ``ListenAlongModel`` and whether it holds the household token (a guest
/// never listens along in 1.5.0).
struct ListenAlongJoin {
    let model: ListenAlongModel
    let paired: Bool
}

/// "Listen along" on a room's now-playing (Music's room cards). Drawn only
/// when ``ListenAlongModel/mayJoin(_:paired:away:)`` says so.
struct ListenAlongJoinButton: View {

    let model: ListenAlongModel
    let room: String

    static let identifier = "music.listenAlong.join"

    var body: some View {
        Button {
            model.join(room)
        } label: {
            HStack(spacing: 8) {
                Image(systemName: "headphones").accessibilityHidden(true)
                Text(ListenAlongStrings.join)
                    .font(.subheadline.weight(.semibold))
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(.horizontal, 14)
            .frame(minHeight: 44)
            .contentShape(Capsule())
            .background(Color(.secondarySystemBackground), in: Capsule())
        }
        .buttonStyle(.plain)
        .foregroundStyle(Color.brandInk)
        .accessibilityLabel(ListenAlongStrings.joinLabel(room))
        .accessibilityIdentifier(Self.identifier)
    }
}

/// A playing room's listen-along row on its card (Android's
/// `ListenAlongRow`): who listens along, in the web card's words, and this
/// phone's Join — or Leave, while it listens to this room.
struct ListenAlongRow: View {

    let room: NowPlayingRoom
    let listen: ListenAlongJoin?

    static let leaveIdentifier = "music.listenAlong.leave"

    var body: some View {
        let line = ListenAlongStrings.listenersLine(room.listeners)
        let model = listen?.model
        let listening = model?.listeningTo(room.roomID) == true
        let joins = listen.map { $0.model.mayJoin(room, paired: $0.paired) } ?? false
        if line != nil || listening || joins {
            HStack(spacing: 8) {
                if let line {
                    Text(line)
                        .font(.caption)
                        .foregroundStyle(Color.fgMuted)
                        .lineLimit(1)
                        .accessibilityIdentifier("music.listenAlong.listeners")
                }
                Spacer(minLength: 0)
                if listening, let model {
                    Button {
                        model.leave()
                    } label: {
                        Text(ListenAlongStrings.leave)
                            .font(.subheadline.weight(.semibold))
                            .padding(.horizontal, 8)
                            .frame(minWidth: 44, minHeight: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .foregroundStyle(Color.fgMuted)
                    .accessibilityIdentifier(Self.leaveIdentifier)
                } else if joins, let model {
                    ListenAlongJoinButton(model: model, room: room.roomID)
                }
            }
        }
    }
}

/// "Listening along with <room>": the bar docked over the phone bar while
/// this phone plays a room's music (LISTEN-ALONG.md §4). Pause, resume,
/// skip, previous and add to queue act on the whole shared queue, for every
/// room; **Leave** is the phone's stop, and there is no other.
struct ListenAlongBar: View {

    let listen: ListenAlongModel
    let shell: ShellModel

    @State private var queueOpen = false
    @State private var lyricsOpen = false
    /// Whether the house gives this phone lyrics for the room's song
    /// (``ListenLyricsOffer``): asked again on every now-playing read until
    /// the house has given a definite answer for the song.
    @State private var offer = ListenLyricsOffer()
    @Environment(\.dynamicTypeSize) private var typeSize

    static let identifier = "listenAlong.bar"

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 8) {
                Image(systemName: "headphones")
                    .foregroundStyle(listen.reconnecting ? Color.fgMuted : Color.brandInk)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 1) {
                    Text(headline)
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(listen.reconnecting ? Color.fgMuted : Color.brandInk)
                        .fixedSize(horizontal: false, vertical: true)
                    if let title = listen.song?.title, !title.isEmpty {
                        Text(songLine(title))
                            .font(.subheadline)
                            .lineLimit(1)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .accessibilityElement(children: .combine)
                .accessibilityIdentifier(Self.identifier)
                // Icon and word at ordinary sizes, the icon alone (labelled)
                // when type is large; at accessibility sizes it moves to a
                // line of its own below. Leave stays on this line always.
                if showsLyrics, !typeSize.isAccessibilitySize {
                    lyricsButton(word: typeSize <= .xxLarge)
                }
                Button {
                    listen.leave()
                } label: {
                    Text(ListenAlongStrings.leave)
                        .font(.subheadline.weight(.semibold))
                        .padding(.horizontal, 8)
                        .frame(minWidth: 44, minHeight: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .foregroundStyle(Color.errInk)
                .accessibilityIdentifier("listenAlong.leave")
            }
            if showsLyrics, typeSize.isAccessibilitySize {
                HStack { lyricsButton(word: true); Spacer(minLength: 0) }
            }
            if listen.phase == .listening {
                HStack(spacing: 4) {
                    control("backward.end.fill", MusicTransportAction.previous.label) {
                        listen.control(.previous)
                    }
                    control(
                        listen.isPaused ? "play.fill" : "pause.fill",
                        listen.isPaused ? MusicTransportAction.resume.label : MusicTransportAction.pause.label
                    ) {
                        listen.togglePause()
                    }
                    control("forward.end.fill", MusicTransportAction.skip.label) {
                        listen.control(.skip)
                    }
                    if listen.hostRoom != nil, shell.isPaired, shell.queueTools() != nil {
                        control("text.badge.plus", ListenAlongStrings.addToQueue) { queueOpen = true }
                    }
                    Spacer(minLength: 0)
                    if listen.isPaused {
                        Text(ListenAlongStrings.paused)
                            .font(.caption)
                            .foregroundStyle(Color.fgMuted)
                    }
                }
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 6)
        .background(.bar)
        // Whether the room's song has words to show: asked per song, and
        // again on each now-playing read (the heartbeat's too) while the
        // answer was only a failed read.
        .task(id: AskKey(track: listen.heard?.trackID, reads: listen.reads)) {
            await offer.refresh(trackID: listen.heard?.trackID, store: shell.lyricsStore)
        }
        .sheet(isPresented: $lyricsOpen) {
            ListenLyricsSheet(listen: listen, shell: shell)
        }
        .sheet(isPresented: $queueOpen) {
            if let host = listen.hostRoom, let tools = shell.queueTools() {
                RoomQueueSheet(room: host, tools: tools)
            }
        }
    }

    private struct AskKey: Hashable {
        let track: Int64?
        let reads: Int
    }

    private var showsLyrics: Bool { offer.shows(trackID: listen.heard?.trackID) }

    /// The Lyrics button: on the top line with its word, or the icon alone
    /// (labelled "Lyrics") when type is large, or on its own line.
    private func lyricsButton(word: Bool) -> some View {
        Button {
            lyricsOpen = true
        } label: {
            HStack(spacing: 4) {
                Image(systemName: "quote.bubble").accessibilityHidden(true)
                if word {
                    Text(ListenAlongStrings.lyrics)
                        .font(.subheadline.weight(.semibold))
                }
            }
            .padding(.horizontal, 8)
            .frame(minWidth: word ? nil : 44, minHeight: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .foregroundStyle(Color.brandInk)
        .accessibilityLabel(ListenAlongStrings.lyrics)
        .accessibilityIdentifier(Self.lyricsIdentifier)
    }

    static let lyricsIdentifier = "listenAlong.lyrics"

    private var headline: String {
        let room = listen.shownRoom ?? ""
        if listen.phase == .joining { return ListenAlongStrings.joiningWith(room) }
        return listen.reconnecting ? ListenAlongStrings.reconnecting : ListenAlongStrings.listeningWith(room)
    }

    private func songLine(_ title: String) -> String {
        guard let artist = listen.song?.artist, !artist.isEmpty else { return title }
        return "\(title) · \(artist)"
    }

    private func control(_ symbol: String, _ label: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: symbol)
                .frame(width: 44, height: 44)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .foregroundStyle(Color.primary)
        .accessibilityLabel(label)
    }
}

/// The room's lyrics, timed to what this phone hears (Android's
/// `ListenLyricsSheet`): the app's usual lyrics view
/// (``MusicLyricsPanelView``) over ``MusicRoomLyricsModel``'s listening-along
/// mode, which follows the song and the phone's own delay. It goes with the
/// bar when listening along ends.
struct ListenLyricsSheet: View {

    let listen: ListenAlongModel
    let shell: ShellModel

    @State private var lyrics: MusicRoomLyricsModel?
    @Environment(\.dismiss) private var dismiss

    static let identifier = "listenAlong.lyrics.sheet"

    var body: some View {
        NavigationStack {
            VStack(alignment: .leading, spacing: 8) {
                if let title = listen.song?.title, !title.isEmpty {
                    Text(title)
                        .font(.subheadline.weight(.semibold))
                        .lineLimit(1)
                }
                if listen.heard?.trackID == nil || lyrics?.result == .hidden {
                    // The room went on to something outside the library.
                    Text(MusicMoreStrings.noLyricsForThisSong)
                        .font(.footnote)
                        .foregroundStyle(Color.fgMuted)
                } else if let lyrics {
                    MusicLyricsPanelView(lyrics: lyrics, open: true, titled: false, listHeight: 420)
                }
                Spacer(minLength: 0)
            }
            .padding(16)
            .frame(maxWidth: .infinity, alignment: .leading)
            .navigationTitle(
                listen.shownRoom.flatMap { $0.isEmpty ? nil : $0 }.map { MusicMoreStrings.lyrics + " · " + $0 } ?? MusicMoreStrings.lyrics
            )
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button(MusicStrings.close) { dismiss() }
                }
            }
        }
        .accessibilityIdentifier(Self.identifier)
        .task {
            if lyrics == nil {
                lyrics = MusicRoomLyricsModel(
                    listeningTo: listen, store: shell.lyricsStore, nudges: shell.lyricsNudges
                )
            }
        }
        .onChange(of: listen.isActive) { _, active in
            if !active { dismiss() }
        }
    }
}
