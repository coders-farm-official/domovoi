import DomovoiKit
import SwiftUI

/// Audiobooks: every book on the server, a page at a time, and one book's
/// chapters and your place in it.
///
/// `android/.../ui/screens/audiobooks/AudiobooksScreen.kt` and `BookPage.kt`.
/// `ScreenRouter.kt:63` wraps the Android screen in a `SourceSwitchPage` over
/// two halves — the server's library and the phone's saved shelf — and **this
/// is the server half**. The device half (`SavedBooksScreen.kt`, the download
/// jobs, the upload picker) is the PhoneMedia item's, and this view is
/// deliberately one view with no chrome of its own so that wrapping it is one
/// line in the slot.
///
/// ### What is here
///
/// The library with its search, its three sorts and its count; `reindex` in
/// the header, which re-walks the server's audiobooks folder and says how
/// many books it found. A book opens its own page: the cover, who read it,
/// how long it runs, where you are, and a row per chapter that plays from
/// there. `play` asks first when you have a place in the book or when a room
/// of the same listener got further — "continue from the kitchen (2 h 13 m)",
/// the owner decision of 2026-10-20.
///
/// ### What is not, and why there is no control for it
///
/// **Add audiobooks to the server** (`:197-199`, `:428-455`). A document
/// picker, a folder grant and a multipart upload are the PhoneMedia item's,
/// and an `add` button that opens nothing is exactly the control the owner's
/// rule forbids. The empty library says where to put files instead, and
/// points at the `reindex` that is here.
///
/// **The phone's shelf** — the save badge on every card, the per-book progress
/// bar and `discard what was saved` (`:300`, `BookPage.kt:175-212`) — is a
/// managed library of saved books, and is still the PhoneMedia item's.
/// ``AudiobooksModel/shelf`` is the seam and it is nil here, which draws
/// nothing rather than a dead pill. What **is** here since the 2026-11-03
/// batch is the one-off (D47): `save to this device` on a book's own page,
/// which fetches the book — a zip, for a folder book — and hands it to the
/// share sheet.
///
/// ### The listener arrived in the 2026-11-03 batch
///
/// Android's hint chip (`:205`, `:334-344`) is drawn under the header, and
/// **nothing at all** when no listener has been picked, which is Android's own
/// `?: return`. The selector it hints at is in Settings → Phones & browsers,
/// where Android keeps it too (`ConnectionPanel.kt:350-378`), and the person
/// reaches every position this screen reads and writes (D11) — so a place is
/// no longer recorded against the server's *unidentified* listener unless that
/// is what was chosen.
///
/// **Remove from server (admin)** (`BookPage.kt:226-239`). Two independent
/// blockers, either sufficient; ``AudiobookDetailModel`` states both.
///
/// **Play in a room.** Android offers none and the server has no route for
/// it: a cast hands the room library track ids and a book has no library id
/// (`CastPlan.kt:7-26`); a book in a room is a voice path inside the core
/// (`domovoi/handlers/spoken_audio_rooms.py`). The page's subtitle does not
/// promise one. DECISIONS §4.
///
/// ### The list is lazy and no row holds anything
///
/// `LazyVStack`, because this is a files-like page and the owner's standing
/// decision of 2026-10-11 is that those load as you scroll. Android's
/// `LazyVerticalGrid(GridCells.Adaptive(260.dp))` is **one column** under 520
/// dp, which every iPhone in portrait is, so a grid that is always one wide
/// is a list — and the paging threshold stays the grid's 12
/// (``Paging/gridThreshold``) so the two apps ask for page two at the same
/// row. A lazy row is recycled, so no row owns a `Task`: the cover fetch
/// belongs to ``AudiobookCoverStore`` and every write to
/// ``AudiobooksModel``, both of which outlive the row.
struct AudiobooksView: View {

    let model: ShellModel

    @State private var books: AudiobooksModel?
    /// The device id the models below were built for (``ShellModel/watchedDeviceID``): the id is per
    /// house, and a fresh start gives a new one, so a model built under the old one is dropped.
    @State private var devicesBuiltFor: String?

    /// The book whose page is open, or nil for the library.
    ///
    /// Android's `openBook` (`:118`), and for Android's reason rather than by
    /// imitation: the workspace's `NavigationStack` is typed `[Route]`
    /// (`ShellModel.swift:497`), so a book cannot be pushed onto it without a
    /// change to a shared file this item may not make. The page draws its own
    /// back control, as Android's does.
    @State private var openBook: Int64?

    /// The open page's model, kept beside ``openBook`` so the page is not
    /// rebuilt on every redraw — ``AudiobooksModel/detail(bookID:)`` starts an
    /// `ApiRead`, and one per frame would be one request per frame.
    @State private var page: AudiobookDetailModel?

    /// `onAppear`/`onDisappear`, for ``HomeView``'s reason: this screen is
    /// inside the workspace's `NavigationStack`, so a pushed destination
    /// fires `onDisappear` while this view stays in the hierarchy with its
    /// `onChange` live.
    @State private var visible = false

    /// The household, for the "listening as" chip. Android reads the same
    /// list on this screen (`AudiobooksScreen.kt:336`).
    @State private var listeners: PlayerListenerModel?

    /// The one save in flight, held here and not on the book's page: a save
    /// of a six-hour book outlives the back button, and ``SaveToDeviceModel``
    /// is one transfer at a time by design.
    @State private var saves: SaveToDeviceModel?

    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        ZStack {
            Group {
                if let books {
                    if let page, openBook != nil {
                        AudiobookDetailView(
                            detail: page,
                            library: books,
                            onBack: {
                                openBook = nil
                                self.page = nil
                            },
                            saves: saves,
                            shell: model
                        )
                    } else {
                        library(books)
                    }
                } else {
                    // Before the model exists there is nothing to read and
                    // nothing to say about the house; an empty canvas rather
                    // than a spinner, which would claim a request is in
                    // flight.
                    Color.clear
                }
            }
            // **Hidden, not merely behind**, which is
            // ``SettingsPlaceholder``'s finding word for word
            // (`RouteScreen.swift:200`): `.isModal` on ``DialogCard`` stops
            // VoiceOver *navigating* out of the card, but the page is still
            // in the tree and still rendered under a 35% scrim, and Apple's
            // audit went on reporting `Contrast failed` against it —
            // `Frank Herbert`, the meta line and the page's own `play`, all
            // three measured through the dim on 2026-11-02. They were true:
            // that text is unreadable while the question is up. Nothing
            // behind a question is content, so it says so.
            .accessibilityHidden(books?.ask != nil)
            if let books, let ask = books.ask {
                AudiobookResumeDialog(
                    title: ask.plan.title,
                    plan: ask.plan,
                    onPlay: { books.playPlan(from: $0) },
                    onDismiss: { books.dismissAsk() }
                )
            }
        }
        .task(id: model.watchedDeviceID) {
            if DeviceIDWatch.moved(builtFor: devicesBuiltFor, to: model.deviceID) {
                // Another id: the old model's places and remotes were made
                // with the old one. Its open page goes with it, as for a
                // change of house.
                books?.stop()
                books = nil
                openBook = nil
                page = nil
                devicesBuiltFor = model.deviceID
            }
            // Built here and not in `init`, for ``HomeView``'s reason: the
            // model needs the container and a `@State` initialiser runs
            // before the view has one.
            if listeners == nil {
                listeners = PlayerListenerModel(in: model.container, listeners: model.listeners)
            }
            if saves == nil {
                saves = SaveToDeviceModel(in: model.container)
            }
            listeners?.start()
            if books == nil {
                let listeners = model.listeners
                books = AudiobooksModel(
                    in: model.container,
                    deviceID: model.deviceID,
                    // D11: whose rows the server's slot is. A closure, so a
                    // person picked in Settings takes effect on the next save
                    // rather than on the next launch — Android reads
                    // `prefs.listenerPersonId.value` at each request
                    // (`ApiPositionRemote.kt:27`).
                    listener: { listeners.personID },
                    places: Self.keptPlaces()
                )
            }
            if let books {
                // **The Player merge.** Nil draws no `play` anywhere on the
                // screen, and nil is what ``ShellModel/player`` answers on a
                // build with no audio engine — not, as this comment said
                // until review 2, on a phone that has not joined a house.
                //
                // **Reading `model.player` is what builds it**, which is why
                // this is here and not in a `body`: the app's one player is
                // built on first use and never at launch, because a
                // `.playback` session activated at launch stops whatever the
                // person was already listening to.
                //
                // Asked for on **every** appearance and not only when the
                // model is built: ``AudiobooksPhonePlayer/over(_:in:places:)``
                // re-points the place store at the household it is called in,
                // so this is what re-keys it after a move made while this
                // screen was away — the `onChange` below only runs while it is
                // on screen.
                books.player = AudiobooksPhonePlayer.over(
                    model.player,
                    in: model.container,
                    places: books.positions
                )
                books.start()
            }
        }
        .onAppear { visible = true }
        .onDisappear {
            visible = false
            books?.stop()
            listeners?.stop()
        }
        // The file is here: hand it over. ``SaveToDeviceModel/taken()``
        // deletes the copy, because an app that leaves a six-hour book in a
        // directory iOS clears "at some point" is an app holding somebody's
        // gigabyte.
        //
        // **On this view and not on the book's page**, so that going back
        // mid-save does not take the sheet with it.
        .sheet(isPresented: Binding(
            get: { if case .ready = saves?.state { return true } else { return false } },
            set: { if !$0 { saves?.taken() } }
        )) {
            if case .ready(let url, _) = saves?.state {
                FileShareSheet(url: url)
            }
        }
        // A failed save goes to the shell's toast, which outlives this screen
        // — ``FilesView`` and ``PodcastEpisodesSheet`` both do the same.
        .onChange(of: saves?.state) { _, state in
            if case .failed(let why) = state {
                model.showToast(why)
                saves?.taken()
            }
        }
        // **The toast is the shell's**, drawn over the whole app
        // (`AppShellView.swift:36`), because a toast about a reindex that
        // failed must outlive a scroll and does outlive this screen.
        .onChange(of: books?.toast) { _, text in
            guard let said = text else { return }
            model.showToast(said)
            books?.setToast(nil)
        }
        .onChange(of: model.inputs.serverURL) { _, _ in
            guard visible else { return }
            // The open page is the old house's book. Closed before the model
            // is told, so nothing reads a book id against a server that has
            // never heard of it — [[read-after-await-wrong-key]] in its
            // simplest form.
            openBook = nil
            page = nil
            books?.serverChanged()
            saves?.serverChanged()
            // **The adapter is re-asked for, not kept.** The player itself
            // is the app's one player and survives the move —
            // ``ShellModel/refresh()`` has already told it, which is what
            // drops the old house's book out of its queue. What must be
            // re-keyed is the **place store**: the adapter built in `.task`
            // above carried the household that was connected then, and kept
            // across a move it would go on stamping every item's `origin`
            // with the old house, so ``AudiobookPlaces`` would record places
            // under the old key while ``AudiobookDetailModel`` reads the new
            // one — a book page showing no place however long you listen —
            // and ``BookPositionSync/push(bookID:server:)`` would match no
            // remote and send nothing up for ever.
            if let books {
                books.player = AudiobooksPhonePlayer.over(
                    model.player,
                    in: model.container,
                    places: books.positions
                )
            }
        }
    }

    // MARK: - the library

    @ViewBuilder
    private func library(_ books: AudiobooksModel) -> some View {
        ScrollViewReader { scroller in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 16) {
                    header(books)
                    listeningAsChip
                    searchField(books)
                    sortChips(books)
                    list(books)
                }
                .padding(16)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            // A new sort or search **opens at the top**. Batch 18 on Android:
            // the grid opened where the *old* list was scrolled to, the first
            // book out of view, because a lazy grid follows the old first
            // row's key into the new list (`:143-150`). The model raises
            // ``AudiobooksModel/wantsTop`` only once a page of the new list
            // has landed, which is the wait Android spells as a reload.
            .onChange(of: books.wantsTop) { _, wants in
                guard wants else { return }
                if let first = books.books.first?.id {
                    scroller.scrollTo(first, anchor: .top)
                }
                books.toppedTheList()
            }
        }
    }

    /// Android's hint chip (`AudiobooksScreen.kt:205`, `:333-344`):
    /// `listening as <name>`, and **nothing at all** when no listener has been
    /// picked — Android's own `val id = listenerId ?: return`. A chip reading
    /// `listening as nobody` would be a line of furniture on every phone in
    /// the house that has never touched the setting.
    ///
    /// Under the header rather than at the foot: a `LazyVStack`'s foot is not
    /// built until it is scrolled to, so on a library of two hundred books it
    /// is nowhere (the finding that moved the podcast sheet's chip in train
    /// S004).
    @ViewBuilder
    private var listeningAsChip: some View {
        if let listeners, listeners.showsChip {
            Text(listeners.chip)
                .font(.caption)
                .foregroundStyle(Color.brandInk)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 10)
                .frame(minHeight: 28)
                .background(.quaternary.opacity(0.3), in: Capsule())
        }
    }

    private func header(_ books: AudiobooksModel) -> some View {
        HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text(AudiobooksStrings.title)
                    .font(.title2)
                    .accessibilityAddTraits(.isHeader)
                    .fixedSize(horizontal: false, vertical: true)
                Text(AudiobooksStrings.subtitle)
                    .font(.footnote)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 8)
            reindexButton(books)
        }
    }

    /// `reindex` / `indexing…` (`:200-202`).
    ///
    /// A **word**, as Android has it, and not Videos' `…` menu: there is one
    /// job on this screen rather than two, and a menu with a single item is a
    /// tap more for nothing. While the POST is in flight the label says
    /// `indexing…` and the button is disabled — the one state where pressing
    /// it again would start a second walk of the same folder.
    private func reindexButton(_ books: AudiobooksModel) -> some View {
        Button(books.reindexing ? AudiobooksStrings.indexing : AudiobooksStrings.reindex) {
            books.reindex()
        }
        // Android's `OutlinedButton` (`AudiobooksScreen.kt:200`): no fill, so
        // the label is read on the page and not on a wash of itself — the
        // `.bordered` chip was 4.38:1 (unit mx-ink, InkButtonStyles.swift).
        .buttonStyle(InkOutlineButtonStyle())
        .disabled(books.reindexing)
        .accessibilityLabel(AudiobooksStrings.reindex)
    }

    /// The search box — **a different control at an accessibility size**.
    ///
    /// ``MusicFilters/searchField``'s shape and its reason: Apple's audit
    /// named Music's field at AX5 for "Text of this element may be clipped at
    /// larger Dynamic Type sizes", and a search you can see half of is the
    /// fault the server address field was given `axis: .vertical` for. It is
    /// **not** vertical at the ordinary sizes, because a search box
    /// permanently two lines tall is a worse screen for everybody who never
    /// changes their type size.
    ///
    /// The accessibility variant has **no `submitLabel`**: a vertical field is
    /// a multi-line one and its Return key puts in a newline, so a key
    /// labelled `search` would say one thing and do another — the defect
    /// found in three screens on 2026-11-02. Nothing is lost: the list has
    /// always searched as you type (``AudiobooksModel/typed(_:)``), and the
    /// key was never what ran it. The newline is stripped as it arrives, so a
    /// needle can never carry one into `&q=`.
    @ViewBuilder
    private func searchField(_ books: AudiobooksModel) -> some View {
        if typeSize.isAccessibilitySize {
            TextField(
                AudiobooksStrings.searchPlaceholder,
                text: Binding(
                    get: { books.search },
                    set: { typed in
                        books.typed(String(typed.filter { !$0.isNewline }))
                    }
                ),
                // Owner answer 65's vertical leg. Train I005 measured one vertical-axis
                // field (Music's, at AX5: 1.70:1 with both `UITextField` placeholder
                // setters swizzled), and the swizzle did not reach it, so the hint is
                // passed as a prompt here too; whether the swizzle would reach this
                // particular field is unmeasured.
                prompt: ShellHintPrompt.text(AudiobooksStrings.searchPlaceholder),
                axis: .vertical
            )
            .lineLimit(2...)
            .padding(.horizontal, 8)
            .padding(.vertical, 10)
            .background(
                Color(.secondarySystemBackground),
                in: RoundedRectangle(cornerRadius: 8)
            )
            .overlay {
                RoundedRectangle(cornerRadius: 8).strokeBorder(.quaternary)
            }
            .textInputAutocapitalization(.never)
            .autocorrectionDisabled()
            .accessibilityLabel(AudiobooksStrings.searchPlaceholder)
        } else {
            TextField(
                AudiobooksStrings.searchPlaceholder,
                text: Binding(get: { books.search }, set: { books.typed($0) })
            )
            .textFieldStyle(.roundedBorder)
            .textInputAutocapitalization(.never)
            .autocorrectionDisabled()
            .submitLabel(.search)
            .accessibilityLabel(AudiobooksStrings.searchPlaceholder)
        }
    }

    /// `title` · `author` · `newest` (`:211-223`).
    ///
    /// Three of them and no more: `sort` is a `Literal` on the server
    /// (`audiobooks.py:86`), so a fourth value is a 422 — which is why
    /// ``AudiobooksSort`` is the whole set and the chips are drawn from it
    /// rather than from a list written here.
    ///
    /// A row that becomes a **column** rather than squeezing, as Music's
    /// filter row does: `minimumScaleFactor` is rejected throughout this app
    /// and three pills do not fit a phone's width at an accessibility size.
    private func sortChips(_ books: AudiobooksModel) -> some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 8) { chips(books) }
            VStack(alignment: .leading, spacing: 8) { chips(books) }
        }
    }

    @ViewBuilder
    private func chips(_ books: AudiobooksModel) -> some View {
        ForEach(AudiobooksSort.allCases, id: \.self) { sort in
            AudiobooksSortChip(sort: sort, chosen: books.sort == sort) {
                books.choose(sort)
            }
        }
    }

    // MARK: - the rows

    @ViewBuilder
    private func list(_ books: AudiobooksModel) -> some View {
        if let count = books.countText {
            Text(count)
                .font(.footnote)
                .foregroundStyle(Color.fgMuted)
                .fixedSize(horizontal: false, vertical: true)
        }
        // Three states, not two: a list that has not answered is not an empty
        // list (``PagedState/loaded``).
        if !books.list.state.loaded {
            ProgressView()
                .frame(maxWidth: .infinity, alignment: .center)
                .accessibilityLabel(AudiobooksStrings.title)
        }
        ForEach(Array(books.books.enumerated()), id: \.element.id) { index, book in
            AudiobooksBookRow(book: book, model: books) {
                page = books.detail(bookID: book.id)
                openBook = book.id
            }
            .id(book.id)
            .onAppear {
                // The guarded question, never a bare "the last row appeared":
                // a one-screen list's last row is on screen from the start,
                // and asking then is the iOS shape of Android's `nearEnd`
                // bug.
                if books.shouldLoadMore(lastVisible: index) {
                    books.list.loadMore()
                }
            }
        }
        // Two lines, and which two says which emptiness it is: a search that
        // matched nothing names the needle back, a house with no books says
        // where to put some (``AudiobooksModel/emptyNote``). Getting these the
        // wrong way round tells somebody with a library that they have none.
        if let note = books.emptyNote {
            VStack(alignment: .leading, spacing: 4) {
                Text(note.title)
                    .font(.subheadline)
                    .fixedSize(horizontal: false, vertical: true)
                Text(note.detail)
                    .font(.footnote)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.vertical, 8)
        }
        footer(books)
    }

    @ViewBuilder
    private func footer(_ books: AudiobooksModel) -> some View {
        let list = books.list.state
        if list.loading, !list.items.isEmpty {
            ProgressView()
                .frame(maxWidth: .infinity, alignment: .center)
        } else if let trouble = list.error {
            // A failed read draws the failure and a retry. **Never an empty
            // library**: "no audiobooks yet" beside a read that did not land
            // is a lie about the house.
            VStack(alignment: .leading, spacing: 8) {
                Text(trouble)
                    .font(.footnote)
                    .foregroundStyle(Color.errInk)
                    .fixedSize(horizontal: false, vertical: true)
                HomeLink(AudiobooksStrings.retry) { books.list.retry() }
            }
        } else if list.canLoadMore {
            // Drawn as well as the scroll trigger, not instead of it: the
            // trigger cannot fire for a list the person has stopped
            // scrolling, and VoiceOver's reader does not scroll at all.
            HomeLink(AudiobooksStrings.loadMore) { books.list.loadMore() }
        }
    }

    // MARK: - where the phone's places rest

    /// Nil — the file in Application Support — except under one DEBUG launch
    /// argument, which gives this screen an **in-memory** store instead.
    ///
    /// `audiobook-places.json` is the one piece of this feature's state that
    /// `reset-fixtures` cannot put back: it is the phone's, not the house's,
    /// and it survives the app being reinstalled over in a Simulator.
    /// ``StubHouseUITests/testAudiobooks_AFreshBookGoesStraightToPlay()``
    /// needs a book with no place *anywhere*, and it is the case that writes
    /// one: it taps the start control and then waits eight seconds for a
    /// question that must not come, and eight seconds of playback is a place.
    /// Train S010's tree showed exactly that — `your place: 0:08 of 8:00:00`
    /// on `uncovered: Tehanu` and a `resume` where the case wanted `play`,
    /// left behind by its own previous run. The app was right; the case could
    /// only pass once per Simulator.
    ///
    /// So the fix is a store that cannot outlive the process, which also
    /// leaves nothing for the next run. `#if DEBUG` and `ProcessInfo` for
    /// ``DomovoiApp/store(vault:)``'s reasons, word for word: it is out of
    /// any build that could ship, and a launch argument lives for one process
    /// where a default would persist and outlive the test that set it.
    ///
    /// Only this screen's own store. The player reads it through
    /// ``AudiobooksModel/positions``, so a seeded launch keeps nothing
    /// anywhere; nothing else on the phone is touched.
    private static func keptPlaces() -> (any SavedState)? {
        #if DEBUG
        if ProcessInfo.processInfo.arguments.contains("-domovoi-audiobook-places-fresh") {
            return BookPositionMemory()
        }
        #endif
        return nil
    }
}

/// One sort chip: the word, and whether it is the one in force.
///
/// Android's `FilterChip` (`:214`). The chosen chip is **the brand fill with
/// `brandFg` on it** rather than amber text, which would be 2.05:1, and it
/// says which it is to VoiceOver with `.isSelected` as well as by colour —
/// this app's standing rule that a colour is never the only carrier of
/// meaning.
struct AudiobooksSortChip: View {

    let sort: AudiobooksSort
    let chosen: Bool
    let onPick: () -> Void

    var body: some View {
        Button(action: onPick) {
            Text(sort.label)
                .font(.subheadline)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 12)
                .frame(minHeight: 44)
                .contentShape(.rect)
        }
        .buttonStyle(.plain)
        .foregroundStyle(chosen ? Color.brandFg : Color.brandInk)
        .background(
            // Opaque either way: a contrast check cannot read a colour that
            // is whatever happens to be behind it (``HomeTonePill``'s note).
            chosen ? Color.brand : Color(.secondarySystemBackground),
            in: Capsule()
        )
        .accessibilityAddTraits(chosen ? [.isButton, .isSelected] : [.isButton])
    }
}
