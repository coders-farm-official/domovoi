import DomovoiKit
import SwiftUI

/// Music's `player` tab: this phone's own queue, its transport, and the
/// words to what it is playing.
///
/// `PlayerTab.kt`, over ``MusicMorePlayerEngine``.
///
/// ### Nothing conforms to that protocol on this branch, so this is not drawn
///
/// ``MusicTab/shown(hasPlayer:)`` leaves `player` out of the tab bar
/// entirely when ``MusicLocalQueueModel/hasEngine`` is false — not greyed,
/// not empty — and ``MusicView`` draws this only for the tab that is not
/// offered. The audio engine is the separate overnight item "player"; this
/// is the screen that adopts it with one conformance and nothing else moved
/// (DECISIONS). Every rule the tab needs is already specified by a test:
/// which entry the lyrics follow, which chapter is current, what a cast
/// sends and what it refuses are ``MusicLocalQueueModel``'s and
/// ``MusicCastPlanner``'s.
///
/// ### The queue is emitted a row at a time, and the position is not in it
///
/// Android's own comment is the reason: the single-item version "built a
/// clickable row with three icon buttons for EVERY queue entry on the main
/// thread in one frame: with a few thousand tracks queued that froze the app
/// for seconds, then ran it out of memory (the 2026-09-30 freeze and crash)"
/// (`PlayerTab.kt:80-85`). So the rows are a `LazyVStack`, and the seek row
/// is the **only** piece that reads ``MusicLocalQueueModel/positionSec`` —
/// everything else reads the queue, the index and the target, which a
/// position tick does not change.
///
/// ### What is not, and why there is no control for it
///
/// * **"Save queue as playlist"** is under the queue's search box now
///   (``QueueAddBox``, 21b5ccfb), offered only with a library song queued.
/// * **Songs stored on the phone** (``MusicPlayKind/device``). This app has
///   no list of them; it is the `phonemedia` item's.
/// * **Speed and chapters while casting.** A room plays at its own rate and
///   reports a title and nothing else, so neither can be acted on — the
///   model answers both (``MusicLocalQueueModel/maySetSpeed`` and
///   ``MusicLocalQueueModel/chapters``) and the sections are absent rather
///   than inert.
struct MusicPlayerTabView: View {

    let player: MusicLocalQueueModel
    let covers: MusicCoverStore

    /// The lyrics for whatever is playing, or nil when there is no track with
    /// a library id to look one up by.
    let lyrics: MusicRoomLyricsModel?

    /// The rooms the **server** reported, for "Play on…": empty while the
    /// house isn't answering (``MusicPlayOn/rooms(_:failed:)``).
    let rooms: [String]

    /// The panel tab this open player has settled on. It moves only when the
    /// person taps a tab, never with a change of song
    /// (``MusicPlayerPanelState``). The session's pick, for where a player
    /// opens, is ``MusicPlayerPanelMemory``.
    @State private var panelState = MusicPlayerPanelState()

    /// The height the lyrics and queue panels keep from song to song, so a
    /// skip never grows or shrinks the page under the person's thumb.
    @ScaledMetric(relativeTo: .body) private var panelHeight: CGFloat = 300

    /// The last cover drawn in the head, held until the next one has loaded.
    @State private var heldCover: MusicCover?

    /// The queue's search box has focus: the queue holds still.
    @State private var searchFocused = false

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            if player.isEmpty {
                empty
            } else {
                head
                if player.maySeek { seek } else if player.isRemote, player.face.fromRoom { roomClock }
                transport
                // "Play on…" by the transport, labelled (core-0087/0088).
                MusicPlayOnButton(player: player, rooms: rooms)
                if player.maySetSpeed { speeds }
                sleep
                if !player.chapters.isEmpty { chapters }
                panel
            }
        }
    }

    // MARK: - the panel: Lyrics · Queue · Hide

    /// The full player's panel tabs (`PlayerQueueSheet.kt:102-123`,
    /// 3cdd261b) — on this tab because the phone has no mini player and this
    /// is the full player (``MusicPlayerPanelTab``).
    ///
    /// The lyrics panel stays in the hierarchy whichever tab is picked, with
    /// `shown` false when it is not the lyrics tab: its `.task` is what keeps
    /// the words loading, and the default rule — Lyrics when the song has
    /// some — has to know before anyone looks.
    @ViewBuilder
    private var panel: some View {
        let tab = panelTab
        tabStrip(selected: tab)
            // What was drawn is the answer once the lyrics have said whether
            // there are any (``MusicPlayerPanel/settled(shown:tab:lyricsLoading:)``).
            .onChange(of: PanelDrawn(tab: tab, lyricsLoading: lyricsLoading), initial: true) { _, drawn in
                panelState.settle(on: drawn.tab, lyricsLoading: drawn.lyricsLoading)
            }
        if let lyrics {
            MusicLyricsPanelView(lyrics: lyrics, open: true, titled: false, shown: tab == .lyrics)
                .frame(minHeight: tab == .lyrics ? panelHeight : nil, alignment: .top)
        }
        if tab == .queue { queue }
    }

    private struct PanelDrawn: Equatable {
        let tab: MusicPlayerPanelTab
        let lyricsLoading: Bool
    }

    private var lyricsLoading: Bool { lyrics != nil && lyrics?.result == nil }

    /// Whether this song can have a lyrics tab: a library track (the model
    /// has a track), whose words the house did not refuse this viewer.
    private var lyricsTab: Bool {
        guard let lyrics else { return false }
        return lyrics.trackID != nil && lyrics.result != .hidden
    }

    private var panelTab: MusicPlayerPanelTab {
        panelState.tab(
            picked: MusicPlayerPanelMemory.picked,
            lyricsTab: lyricsTab,
            lyricsFound: MusicPlayerPanel.lyricsFound(lyrics?.state),
            lyricsLoading: lyricsLoading
        )
    }

    private func tabStrip(selected: MusicPlayerPanelTab) -> some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 4) {
                ForEach(MusicPlayerPanel.tabs(lyricsTab: lyricsTab), id: \.self) { one in
                    chipButton(one.label, chosen: one == selected) {
                        panelState.pick(one)
                        MusicPlayerPanelMemory.picked = one
                    }
                    .accessibilityIdentifier(one.identifier)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    // MARK: - nothing queued

    private var empty: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(MusicMoreStrings.nothingQueued)
                .font(.subheadline)
                .fixedSize(horizontal: false, vertical: true)
            Text(MusicMoreStrings.nothingQueuedNote)
                .font(.footnote)
                .foregroundStyle(Color.fgMuted)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .center)
        .multilineTextAlignment(.center)
        .padding(.vertical, 24)
    }

    // MARK: - what is playing

    @ViewBuilder
    private var head: some View {
        // While casting this is the room's song (``CastPlayerFace``): its
        // title, artist, album and cover, all from the one reading.
        let face = player.face
        return VStack(alignment: .leading, spacing: 10) {
            if let room = player.castingTo {
                HomeTonePill(label: MusicMoreStrings.castingTo(room), tone: .brand)
            }
            HStack(alignment: .top, spacing: 12) {
                // The cover of the song being played: the room's, from its
                // reading, while casting — never the phone's queue entry,
                // which is only where the cast was sent from. None until the
                // room has been read.
                if let trackID = face.coverTrackID {
                    MusicCoverView(trackID: trackID, size: 112, corner: 10, covers: covers, holdLast: true)
                }
                VStack(alignment: .leading, spacing: 2) {
                    Text(face.title ?? MusicStrings.unknownTitle)
                        .font(.title3)
                        .fixedSize(horizontal: false, vertical: true)
                    if let artist = face.artist, !artist.isEmpty {
                        Text(artist)
                            .font(.subheadline)
                            .foregroundStyle(Color.fgMuted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if let album = face.album, !album.isEmpty {
                        Text(album)
                            .font(.footnote)
                            .foregroundStyle(Color.fgMuted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .accessibilityElement(children: .combine)
                // **"Stop and close"** — the "×" Android and the web put on
                // the mini player (`MiniPlayer.kt`, d19efd9c; `player.jsx`).
                // This app has no docked bar: this tab is where the phone's
                // queue is shown, so this is where it is shut. It stops,
                // empties the queue and the tab goes back to "nothing
                // queued"; while casting it stops the room first, and a room
                // that says it didn't keeps everything and is said
                // (``MusicLocalQueueModel/stopAndClose()``). The transport's
                // `stop` below is `PlayerTab.kt:392`'s and is unchanged.
                // Casting to a room of a group, it stops the whole group,
                // and says so (``stopAndCloseLabel(_:)``).
                control("xmark", stopAndCloseLabel(player.stopGroup)) {
                    player.stopAndClose()
                }
            }
        }
    }

    /// The bar and the clock — the **only** piece that follows the tick.
    ///
    /// The slider writes ``MusicLocalQueueModel/scrubbingSec`` while a finger
    /// is down and the engine's own position is ignored until it lifts: a bar
    /// that snapped back to the last tick under a finger is the one
    /// interaction everybody notices.
    private var seek: some View {
        let total = player.face.durationSec
        return VStack(alignment: .leading, spacing: 4) {
            Slider(
                value: scrub,
                in: 0...max(total, 1),
                onEditingChanged: { editing in
                    guard !editing, let at = player.scrubbingSec else { return }
                    player.engine?.seek(toSec: at)
                    player.scrubbingSec = nil
                }
            )
            .tint(Color.brand)
            .accessibilityLabel(MusicStrings.title)
            Text("\(fmtDur(player.positionSec)) / \(fmtDur(total))")
                .font(.caption.monospacedDigit())
                .foregroundStyle(Color.fgMuted)
        }
    }

    /// While casting: the room's clock and the room's song's length, from the
    /// same reading as the title. Read only — a room is not seeked from here.
    private var roomClock: some View {
        let face = player.face
        let at = face.roomElapsedSec ?? 0
        let total = face.durationSec
        return VStack(alignment: .leading, spacing: 4) {
            Slider(value: .constant(min(at, max(total, 1))), in: 0...max(total, 1))
                .tint(Color.brand)
                .disabled(true)
                .accessibilityLabel(MusicStrings.title)
            Text("\(fmtDur(at)) / \(face.isLive ? MusicMoreStrings.live : fmtDur(total))")
                .font(.caption.monospacedDigit())
                .foregroundStyle(Color.fgMuted)
        }
    }

    private var scrub: Binding<Double> {
        Binding(
            get: { player.scrubbingSec ?? player.positionSec },
            set: { player.scrubbingSec = $0 }
        )
    }

    // MARK: - the transport

    /// Previous, play-or-pause, next, stop. Where the queue plays is the
    /// labelled "Play on…" under it (``MusicPlayOnButton``), not an icon at
    /// the end of this row (the owner couldn't find that one).
    ///
    /// The row **wraps** at an accessibility text size rather than squeezing,
    /// as every other control row in this app does.
    private var transport: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 4) { transportButtons }
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 4) { transportButtons }
            }
        }
    }

    @ViewBuilder
    private var transportButtons: some View {
        if player.canPrevious {
            control("backward.end", MusicTransportAction.previous.label) {
                player.engine?.previous()
            }
        }
        control(
            player.engine?.showsPause == true ? "pause.fill" : "play.fill",
            player.engine?.showsPause == true
                ? MusicTransportAction.pause.label
                : MusicTransportAction.resume.label
        ) {
            player.engine?.toggle()
        }
        // Greyed is not a thing this app does: the last entry in a queue has
        // no next, so the control is absent (`PlayerTab.kt:361`'s `canNext`
        // read as presence rather than as an alpha).
        if player.canNext {
            control("forward.end", MusicTransportAction.skip.label) {
                player.engine?.next()
            }
        }
        // Casting to a room of a group the stop stops every room of it
        // (``MusicLocalQueueModel/stopGroup``).
        control("stop.fill", groupStopLabel(player.stopGroup, plain: MusicTransportAction.stop.label)) {
            player.engine?.stop()
        }
    }

    // MARK: - speed and sleep

    private var speeds: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(MusicMoreStrings.speed)
                .font(.caption)
                .foregroundStyle(Color.fgMuted)
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 4) {
                    ForEach(MusicPlayerMath.speeds, id: \.self) { chip in
                        chipButton(
                            MusicMoreStrings.speedLabel(chip),
                            chosen: MusicPlayerMath.isSpeedSelected(chip, speed: player.speed)
                        ) {
                            player.engine?.setSpeed(chip)
                        }
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private var sleep: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(MusicMoreStrings.sleep)
                .font(.caption)
                .foregroundStyle(Color.fgMuted)
            if let left = player.sleepRemainingSec {
                HStack(spacing: 8) {
                    Text(fmtDur(Double(left)))
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(Color.fgMuted)
                    HomeLink(MusicMoreStrings.cancel) { player.engine?.cancelSleep() }
                        .accessibilityLabel(MusicMoreStrings.cancelSleepTimer)
                }
            } else {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 4) {
                        ForEach(MusicPlayerMath.sleepMinutes, id: \.self) { minutes in
                            chipButton(MusicMoreStrings.sleepMinutes(minutes), chosen: false) {
                                player.engine?.setSleep(minutes: minutes)
                            }
                        }
                        chipButton(MusicMoreStrings.endOfTrack, chosen: false) {
                            player.engine?.setSleepEndOfTrack()
                        }
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }

    // MARK: - chapters

    private var chapters: some View {
        VStack(alignment: .leading, spacing: 4) {
            ForEach(Array(player.chapters.enumerated()), id: \.offset) { index, chapter in
                let here = index == player.currentChapter
                Button {
                    player.engine?.seek(toSec: chapter.startSec)
                } label: {
                    HStack(spacing: 8) {
                        Text(chapter.title.isEmpty
                             ? MusicMoreStrings.chapterFallback(index)
                             : chapter.title)
                            .font(.subheadline)
                            .fontWeight(here ? .semibold : .regular)
                            .fixedSize(horizontal: false, vertical: true)
                        Spacer(minLength: 8)
                        Text(fmtDur(chapter.startSec))
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(Color.fgMuted)
                    }
                    .frame(minHeight: 44)
                    .contentShape(.rect)
                }
                .buttonStyle(.plain)
                .foregroundStyle(here ? Color.brandInk : Color.primary)
                .accessibilityAddTraits(here ? [.isButton, .isSelected] : .isButton)
            }
        }
    }

    // MARK: - the queue

    private var queue: some View {
        // The songs that play and were asked for; Up next's picks still to
        // come have their own section under them, and aren't counted
        // (`PlayerTab.kt`, 4fb53334).
        let rows = player.explicitRows
        return VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Text(MusicMoreStrings.queueHeader(rows.count))
                    .font(.caption)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 8)
                if !player.queue.isEmpty {
                    HomeLink(MusicMoreStrings.clear) { player.engine?.clearQueue() }
                }
            }
            // The queue's search box (21b5ccfb): adds where the player plays
            // — the room it casts to, else this phone — and "save as
            // playlist" under it for the library songs queued here.
            QueueAddBox(
                target: .following(castsTo: player.castingTo),
                saveIDs: player.maySaveAsPlaylist ? player.libraryIDsToSave : nil,
                searchFocus: $searchFocused
            )
            MusicPlayerQueueRows(player: player, rows: rows, height: panelHeight, holdStill: searchFocused)
            if player.upNextShown {
                PhoneUpNextSection(player: player)
            }
        }
        // The household's Music mix Autoplay default (1.3.0), read while the
        // queue is on screen so the switch says it until the person flips
        // it here (Android's ReadMixDefaults). Kept under the server asked.
        .task(id: player.upNext?.mayAsk == true) {
            await player.upNext?.readHouseholdDefault()
        }
    }

    // MARK: - the two shapes every control row here uses

    private func control(
        _ symbol: String,
        _ label: String,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            Image(systemName: symbol)
                .frame(minWidth: 44, minHeight: 44)
                .contentShape(.rect)
        }
        .buttonStyle(.plain)
        .foregroundStyle(Color.brandInk)
        .accessibilityLabel(label)
    }

    private func chipButton(
        _ text: String,
        chosen: Bool,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            Text(text)
                .font(.subheadline)
                .fontWeight(chosen ? .semibold : .regular)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 12)
                .frame(minHeight: 44)
                .contentShape(.rect)
        }
        .buttonStyle(.plain)
        .foregroundStyle(chosen ? Color.brandInk : Color.fgMuted)
        .background(chosen ? Color(.secondarySystemBackground) : .clear, in: Capsule())
        .accessibilityAddTraits(chosen ? [.isButton, .isSelected] : .isButton)
    }
}

/// One entry in this phone's queue.
///
/// A tap plays it here — or, **while casting, starts the room there**
/// (`PlayerTab.kt:598-611`): playing it on the phone while a room is also
/// playing would put two players on at once.
/// ``MusicLocalQueueModel/tapped(_:)`` is where that choice lives, so the
/// row is one button either way.
///
/// **A lazy row holds no `Task`.** Every write here is the model's or the
/// engine's, both of which outlive the row, the tab and the screen.
struct MusicPlayerQueueRow: View {

    let player: MusicLocalQueueModel
    let item: MusicPlayerItem
    let index: Int
    /// The rows above and below among those shown: a move never goes into
    /// Up next's picks below (`PlayerTab.kt`, 4fb53334).
    let up: Int?
    let down: Int?
    /// The row marked as playing (``MusicLocalQueueModel/playingRow``): the
    /// room's song's while casting, -1 when the queue does not hold it.
    let playing: Int

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Button {
                player.tapped(index)
            } label: {
                HStack(alignment: .top, spacing: 10) {
                    place
                    VStack(alignment: .leading, spacing: 2) {
                        Text(item.title)
                            .font(.subheadline)
                            .fontWeight(index == playing ? .semibold : .regular)
                            .fixedSize(horizontal: false, vertical: true)
                        if let artist = item.artist, !artist.isEmpty {
                            Text(artist)
                                .font(.caption)
                                .foregroundStyle(Color.fgMuted)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .contentShape(.rect)
            }
            .buttonStyle(.plain)
            edits
        }
        .padding(.vertical, 2)
    }

    /// The number, or the speaker for the entry playing now. The icon is
    /// labelled rather than hidden: the semibold title is not something
    /// VoiceOver reads out, so it is the only thing on the row that says
    /// which one this is.
    @ViewBuilder
    private var place: some View {
        if index == playing {
            Image(systemName: "speaker.wave.2.fill")
                .font(.caption)
                .foregroundStyle(Color.brandInk)
                .accessibilityLabel(MusicStrings.nowPlayingHere)
        } else {
            Text("\(index + 1)")
                .font(.caption.monospacedDigit())
                .foregroundStyle(Color.fgMuted)
                .accessibilityHidden(true)
        }
    }

    @ViewBuilder
    private var edits: some View {
        HStack(spacing: 0) {
            if let up {
                control("arrow.up", MusicMoreStrings.moveUp) {
                    player.engine?.move(from: index, to: up)
                }
            }
            if let down {
                control("arrow.down", MusicMoreStrings.moveDown) {
                    player.engine?.move(from: index, to: down)
                }
            }
            control("minus.circle", MusicStrings.removeFromQueue, tint: Color.errInk) {
                player.engine?.remove(at: index)
            }
        }
    }

    private func control(
        _ symbol: String,
        _ label: String,
        tint: Color = .brandInk,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            Image(systemName: symbol)
                .frame(minWidth: 44, minHeight: 44)
                .contentShape(.rect)
        }
        .buttonStyle(.plain)
        .foregroundStyle(tint)
        .accessibilityLabel("\(label) \(item.title)")
    }
}

/// The queue's rows: a list of a fixed height that scrolls on its own and
/// follows the song playing (`PlayerQueueSheet.kt`, #244), so a skip moves
/// the list and not the page.
///
/// Made again each time the Queue tab is shown, which is when following
/// resumes after a scroll by hand (``MusicQueueFollow``).
private struct MusicPlayerQueueRows: View {

    let player: MusicLocalQueueModel
    let rows: [Int]
    let height: CGFloat
    /// The search box above has focus. (There is no drag-reorder here: rows
    /// move with their up/down buttons.)
    var holdStill = false

    @State private var follow = MusicQueueFollow()
    /// The real indices of the rows fully on screen.
    @State private var visible: Set<Int> = []

    private struct Moved: Equatable {
        let index: Int
        let uid: String?
    }

    private var moved: Moved {
        Moved(index: player.playingRow, uid: playingUID)
    }

    private var playingUID: String? {
        let row = player.playingRow
        return player.queue.indices.contains(row) ? player.queue[row].uid : nil
    }

    var body: some View {
        // Once per draw, not once per row: a queue can hold thousands.
        let playing = player.playingRow
        return ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 4) {
                    // Keyed by place as well as uid: a track can be queued
                    // twice, and an Up next pick can be a song already queued.
                    ForEach(Array(rows.enumerated()), id: \.element) { k, index in
                        if player.queue.indices.contains(index) {
                            MusicPlayerQueueRow(
                                player: player, item: player.queue[index], index: index,
                                up: k > 0 ? rows[k - 1] : nil,
                                down: k + 1 < rows.count ? rows[k + 1] : nil,
                                playing: playing
                            )
                            .id(MusicPlayerMath.queueKey(index: index, item: player.queue[index]))
                            .onScrollVisibilityChange(threshold: 0.99) { shown in
                                if shown { visible.insert(index) } else { visible.remove(index) }
                            }
                        }
                    }
                }
            }
            .frame(height: height)
            // A scroll by hand stops the following; `.animating` is this
            // list's own move and is not the person's.
            .onScrollPhaseChange { _, phase in
                if phase == .interacting || phase == .decelerating { follow.userScrolled(at: .now) }
            }
            .onAppear { follow.shownAgain() }
            .onChange(of: moved, initial: true) { _, _ in followPlaying(proxy) }
        }
    }

    private func followPlaying(_ proxy: ScrollViewProxy) {
        let row = player.playingRow
        guard let playing = MusicQueueFollow.playingRow(rows: rows, index: row),
              follow.follows(inView: visible.contains(row), blocked: holdStill, at: .now)
        else { return }
        let top = rows[MusicQueueFollow.scrollRow(playingRow: playing)]
        guard player.queue.indices.contains(top) else { return }
        proxy.scrollTo(MusicPlayerMath.queueKey(index: top, item: player.queue[top]), anchor: .top)
    }
}
