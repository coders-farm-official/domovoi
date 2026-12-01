import Foundation
import Observation

/// The Rooms screen: the roster, the room that is open, the seven tabs, the
/// one-second tick under the song lines, and the writes a phone is allowed to
/// make.
///
/// `SatellitesScreen.kt:80` plus `SatelliteDetail.kt:70` and the six tab
/// composables, whose state is some thirty `remember`s spread over five files.
/// It is a model here for the reason every screen on this track has been one:
/// which room is open, whether a room is playing anything, whether a clock
/// time is one at all, whether a reminder's words may be shown, whether a
/// volume drag has been committed yet and whether an answer that arrived late
/// belongs to the room on screen are all **decisions**, and a view cannot be
/// asked whether it got them right.
///
/// The same view fills two slots, as Android's one composable does with its
/// `embedded` flag (`SatellitesScreen.kt:80`): the `satellites` route and
/// Settings → Rooms. Nothing in here knows which; `embedded` only decides
/// whether the summary line is drawn under a header of its own.
///
/// ### What is not here, and why there is no control for it
///
/// This phone holds the **household device token** and never an admin session
/// (`require_admin_*` is Bearer or dashboard-cookie only), so each of these
/// would 401, 403 or 501 **every time** and is left out under the owner's
/// no-misleading-controls rule. Each line names the gate that decides it.
///
/// * **`restart`** — `web/backend/api/satellites.py:1576-1581`, admin.
/// * **`upgrade`**, with Android's press ledger, upgrade clock and outcome
///   sentences (`SatUpgrade.kt`) — `:1618-1623`, admin security, 501 before
///   setup. The `needs upgrade` pill stays: it is a fact computed from two
///   device-tier reads, and ``RoomsStrings/upgradeIsOnTheDashboard`` says
///   where the button is.
/// * **`save & restart` on the settings tab** — `PATCH …/config` is admin
///   (`:1712-1716`) while the GET is device read, so the fields are shown
///   read-only. No switches, no dropdowns, no numeric fields a tap could
///   pretend to save.
/// * **Starting a room-to-room drop-in** — the core's
///   `/v1/admin/dropin/start` is admin *security* (`domovoi/main.py:2649-2658`)
///   and the web hop adds no gate of its own, so the peer picker and `start`
///   could only ever fail. The owner settled it rather than leaving it to the
///   tier (answers 5 and 53): "phones never create room-to-room drop-ins; a
///   phone can only drop into a room", and Android's button comes out too.
///   **`hang up` is kept**: `/v1/admin/dropin/end` is device tier
///   (`main.py:2718-2721`), and ending a call somebody else started is the
///   one thing a phone in the house genuinely needs here.
///   **"Drop in from this phone" is built** (answer 54, ``DropInCallModel``):
///   that is a different socket on the device tier, and the only call it
///   opens is this phone's own into one room.
/// * **Display controls and logs** — `:1597-1602` and `:1679-1684`, both
///   admin; Android's phone screen draws neither either.
/// * **"Use this phone in a room"** (`SatellitesScreen.kt:169`) — the
///   `roommode` item's card, not this one's.
@MainActor
@Observable
public final class RoomsModel {

    /// The pushes that mean "re-read the roster" (`SatellitesScreen.kt:84-89`).
    ///
    /// `music.now_playing.changed` is in the set although it is not about
    /// satellites: the roster carries each room's `now_playing`, and the song
    /// line is the part of this screen that moves most.
    public static let rosterEvents: Set<String> = [
        "satellites.presence.changed",
        "satellites.wifi.changed",
        "satellites.dropins.changed",
        "music.now_playing.changed",
    ]

    /// The pushes that mean "re-read the rooms and their satellites' health"
    /// (contract §1: the ones the roster's own re-reads come from).
    public static let houseRoomEvents: Set<String> = [
        "satellites.presence.changed",
        "satellites.wifi.changed",
        "satellites.dropins.changed",
        "satellites.display.changed",
        "satellites.pending.changed",
        "room_battery.changed",
        // A satellite's connected / version / upgrade moved (an upgrade
        // finished): the room cards turn green without a reload.
        "satellites.health.changed",
    ]

    /// The ticker's period (`SatellitesScreen.kt:101`).
    public static let tickMs: Int64 = 1000

    /// How long a volume drag settles before it is sent
    /// (`SatOverviewTab.kt:276`).
    public static let volumeDebounceMs: Int64 = 300

    let container: AppContainer
    let nowMs: @Sendable () -> Int64
    let wait: @Sendable (Int64) async throws -> Void

    /// The roster, re-read on the four pushes.
    public let roster: ApiRead<[RoomsSatellite]>

    /// The rooms, each with its satellites and their health (1.5.0,
    /// `GET /api/rooms`). Re-read on ``houseRoomEvents`` and on focus.
    public let houseRooms: ApiRead<HouseRoomsDoc>

    /// The server's own git SHA — one read for the whole screen rather than
    /// one per opened room, which is what Android's `rememberApi` inside the
    /// overview composable amounts to (`SatOverviewTab.kt:75`).
    public let version: ApiRead<RoomsVersionInfo>

    /// What `/api/capabilities` says a source slug's tone is. Read for the
    /// recently-played pill and nothing else.
    public let capabilities: ApiRead<Capabilities>

    /// Whether the screen is up. See received(_:).
    public private(set) var onScreen = false

    public private(set) var openRoomID: String?
    public private(set) var tab: RoomsTab = .overview

    /// The satellite open inside the Satellites tab, or nil for its list.
    public private(set) var openSatelliteID: String?

    /// Each room's "Upgrade all", kept here so a run outlives the tab, keyed
    /// by house and room (``upgradeKey(_:house:)``): two houses can both have a
    /// `kitchen`. Not observed: a view reads the run itself, which is.
    @ObservationIgnored private var upgradeRuns: [String: RoomUpgradeAll] = [:]
    /// The task running each house-and-room's "Upgrade all", cancelled when
    /// the app moves house or the screen goes (``serverChanged()``,
    /// ``stop()``). Also what keeps a second tap from starting a second run.
    @ObservationIgnored private var upgradeTasks: [String: Task<Void, Never>] = [:]
    public private(set) var toast: String?

    /// What is typed into the broadcast field.
    public var broadcastDraft = ""

    public internal(set) var broadcasting = false

    /// The phone's clock, as this model reads it.
    ///
    /// Public because every relative time on this screen — `2h ago`,
    /// `fires in 3m`, a timer's remaining seconds — is rendered in a view
    /// against the same clock the rules take, and ``nowMs`` itself is the
    /// injected closure the tests replace.
    ///
    /// It reads the **stored** ``tickedMs``, so a body that reads it is an
    /// `@Observable` dependent of the tick and is redrawn once a second.
    /// Reading the `nowMs` closure alone registers nothing — a computed
    /// property over a `let` closure is not observed, and the timers tab's
    /// countdown froze for exactly that reason. `max` of the two so a redraw
    /// for any other reason still sees a current clock, which is what
    /// ``HomeModel/nowMs`` does (`HomeScreen.kt:131`).
    public var clockMs: Int64 { max(tickedMs, nowMs()) }

    /// The wall clock as of the last ``tick()``. Stored, and therefore
    /// observed; see ``clockMs``. Android ticks for the same reason
    /// (`SatHistoryTabs.kt:447-453`, "1s tick so the remaining column counts
    /// down between fetches").
    public private(set) var tickedMs: Int64

    /// Seconds to add to each room's reported `elapsed_sec`, so the song
    /// clocks move between reads (`SatellitesScreen.kt:108`).
    ///
    /// It is **not** a wall-clock difference the view computes: the base is
    /// reset whenever a fresh payload lands with a different
    /// `(room, elapsed, title)` key, which is how the clock follows the
    /// server's canonical reading rather than drifting away from it.
    public private(set) var extraSec: Double = 0

    private var tickBaseMs: Int64
    private var payloadKey = ""
    private var tickLoop: Task<Void, Never>?
    private var eventSink: Int?

    /// One room's reads and its own small state, built the first time that
    /// room is opened and kept while the screen is up.
    private var byRoom: [String: RoomsRoomModel] = [:]

    /// The house this model's tasks were started for.
    ///
    /// Every `Task` here takes this number **before its first await** and asks
    /// ``stillHome(_:)`` after it — the read-after-await rule that cost this
    /// track its top defect class, where an answer for house A landed under
    /// house B. A counter and not the address, because leaving a house and
    /// coming back is also a change (``ChatModel`` records the same reasoning
    /// at length).
    /// Internal rather than private because the writes live in
    /// `RoomsWrites.swift`, and `private` in Swift is file-scoped.
    var houseEpoch = 0

    func stillHome(_ epoch: Int) -> Bool { epoch == houseEpoch }

    /// The volume drag's debounce, which lives on the model and not on a row:
    /// **a lazy row never holds a `Task`**, and a slider that scrolled out of
    /// the list mid-drag would otherwise take its pending POST with it.
    var volumeDebounce: Task<Void, Never>?

    public init(
        in container: AppContainer,
        nowMs: @Sendable @escaping () -> Int64 = { Int64(Date().timeIntervalSince1970 * 1000) },
        wait: @Sendable @escaping (Int64) async throws -> Void = {
            try await Task.sleep(for: .milliseconds($0))
        }
    ) {
        self.container = container
        self.nowMs = nowMs
        self.wait = wait
        self.tickBaseMs = nowMs()
        self.tickedMs = nowMs()

        let client = container.client
        self.roster = ApiRead(in: container, eventTypes: Self.rosterEvents) {
            try await client.get(RoomsApi.roster, as: [RoomsSatellite].self)
        }
        self.houseRooms = ApiRead(in: container, eventTypes: Self.houseRoomEvents) {
            try await client.get(RoomsApi.houseRooms, as: HouseRoomsDoc.self)
        }
        self.version = ApiRead(in: container) {
            try await client.get(RoomsApi.version, as: RoomsVersionInfo.self)
        }
        self.capabilities = ApiRead(in: container) {
            // ``Capabilities/fetch(using:)`` and not a plain `get`: the route
            // is Open, so its 200 must not clear a pairing screen a household
            // read's 401 just raised — the flicker that read's own comment
            // exists to prevent. It never throws, which is also why the
            // recently-played pill falls back to neutral rather than failing.
            await Capabilities.fetch(using: client)
        }
        // Last: it captures `self`, and it is what keeps the song clocks
        // honest — see ``extraSec``.
        roster.onValue = { [weak self] in self?.rosterLanded() }
    }

    // MARK: - what the roster says

    public var rooms: [RoomsSatellite] { roster.data ?? [] }

    public var onlineCount: Int { rooms.filter(\.online).count }

    /// `"1 online · 1 offline · 2 provisioned"`.
    public var summary: String { roomsSummary(rooms) }

    /// The room that is open, **as the roster has it now** — never a copy
    /// taken when it was opened. A room that goes offline while its detail is
    /// up has to say so.
    public var openRoom: RoomsSatellite? {
        guard let openRoomID else { return nil }
        return rooms.first { $0.roomID == openRoomID }
    }

    /// The server's SHA, or nil while that read has not answered. A nil here
    /// means **unknown**, and ``roomsNeedsUpgrade(coreSha:roomVersion:)``
    /// treats it as such rather than as "behind".
    public var coreSha: String? { version.data?.sha }

    /// What the roster list draws, as one decision rather than four `if`s in a
    /// view (`SatellitesScreen.kt:152-159`). A house whose rooms have no row
    /// yet (every satellite still waiting) still has cards (contract §5).
    public var content: RoomsListContent {
        let rooms = self.rooms
        let houseRoomList = houseRooms.data?.rooms ?? []
        if roster.loading && rooms.isEmpty && houseRoomList.isEmpty { return .loading }
        if let error = roster.error, rooms.isEmpty, houseRoomList.isEmpty { return .failed(error) }
        if rooms.isEmpty && houseRoomList.isEmpty { return .empty }
        return .rooms(rooms)
    }

    // MARK: - rooms and their satellites (1.5.0)

    /// The rooms of `GET /api/rooms`, or nil while that read has not answered
    /// (then the cards are the rows, as before).
    public var houseRoomList: [HouseRoom]? { houseRooms.data?.rooms }

    /// The Rooms screen's cards: one per room, a second device's own row
    /// folded into its room, and a room with no row still drawn.
    public var cards: [RoomsCard] { roomsCards(rows: rooms, rooms: houseRoomList) }

    public func houseRoom(_ roomID: String) -> HouseRoom? { houseRooms.data?.room(roomID) }

    /// A room's display name (``roomDisplayName(_:rooms:)``): "Kitchen", the
    /// id only before the rooms read knows it.
    public func displayName(_ roomID: String) -> String { roomDisplayName(roomID, rooms: houseRoomList) }

    /// What a card opens.
    public func target(of card: RoomsCard) -> RoomsLinkTarget {
        roomsCardTarget(card, rooms: houseRoomList ?? [])
    }

    /// Contract §7's rule over what this screen has read.
    public func resolve(satelliteID: String?, roomID: String?) -> RoomsLinkTarget {
        resolveRoomsLink(
            satelliteID: satelliteID, roomID: roomID,
            rooms: houseRoomList ?? [], rowIDs: rooms.map(\.roomID)
        )
    }

    /// Whether both reads a link is resolved against have answered.
    public var canResolveLinks: Bool { roster.answered && houseRooms.answered }

    /// A satellite's own row for its controls (volume, maintenance).
    public func deviceRow(_ sat: HouseSatellite) -> RoomsSatellite {
        satelliteDeviceRow(sat, rows: rooms)
    }

    /// The satellite with this id, as the rooms read has it; for a satellite
    /// in no room yet, made from its own row.
    public func satellite(_ id: String) -> HouseSatellite? {
        if let s = houseRooms.data?.satellite(id) { return s }
        return rooms.first { $0.roomID == id }.map(loneSatellite)
    }

    /// The active house, as ``upgradeRuns`` and ``upgradeTasks`` key it.
    private var activeHouse: String { ServerCredentials.normalize(container.store.serverURL) }

    private func upgradeKey(_ roomID: String, house: String? = nil) -> String {
        "\(house ?? activeHouse)\n\(roomID)"
    }

    /// A room's "Upgrade all" on the active house, made the first time it is
    /// asked for. Pinned to that house: every upgrade it asks for goes only
    /// there, and it stops (``RoomUpgradeAll/run(_:)`` throws) the moment
    /// the app is on another.
    public func upgradeAll(for roomID: String) -> RoomUpgradeAll {
        let house = activeHouse
        let key = upgradeKey(roomID, house: house)
        if let run = upgradeRuns[key] { return run }
        let admin = container.admin
        let client = container.client
        let store = container.store
        let api = RoomAdminApi(client: admin.client)
        let wait = self.wait
        let run = RoomUpgradeAll(deps: RoomUpgradeAllDeps(
            upgrade: { id in
                try await admin.act { h, srv in
                    // Never the house switched to meanwhile, where the same
                    // id can be another device.
                    guard ServerCredentials.normalize(srv) == house else { throw CancellationError() }
                    return try await api.upgrade(id, headers: h, onlyTo: srv)
                }
            },
            readRooms: { try? await client.get(RoomsApi.houseRooms, as: HouseRoomsDoc.self) },
            now: TokenHealth.monotonicMs,
            sleep: wait,
            stillHome: { ServerCredentials.normalize(store.serverURL) == house }
        ))
        upgradeRuns[key] = run
        return run
    }

    /// Whether a room's "Upgrade all" is under way on the active house.
    public func upgradeAllRunning(_ roomID: String) -> Bool {
        upgradeTasks[upgradeKey(roomID)] != nil
    }

    /// Run "Upgrade all" for a room, then say how it went and read again.
    /// One run per house and room: a second tap while one is going (or
    /// before its task has started) does nothing, so no empty toast.
    public func runUpgradeAll(_ room: HouseRoom) {
        let house = activeHouse
        let key = upgradeKey(room.roomID, house: house)
        guard upgradeTasks[key] == nil else { return }
        let run = upgradeAll(for: room.roomID)
        guard !run.busy else { return }
        let targets = roomUpgradeTargets(room).map {
            (id: $0.satelliteID, name: satelliteDisplayName($0, roomName: room.name))
        }
        guard !targets.isEmpty else { return }
        let epoch = houseEpoch
        upgradeTasks[key] = Task { @MainActor [weak self] in
            let said = try? await run.run(targets)
            guard let self else { return }
            // Cancelled: ``cancelUpgrades()`` already took its entry, and a
            // run started since may hold the key now.
            guard !Task.isCancelled else { return }
            self.upgradeTasks[key] = nil
            // Moved house or the screen went: nothing is said.
            guard let said, !said.isEmpty, self.stillHome(epoch),
                  self.activeHouse == house else { return }
            self.say(said)
            self.houseRooms.refresh()
            self.roster.refresh()
        }
    }

    /// Cancel every "Upgrade all" in flight (the app moved house, or the
    /// screen went).
    private func cancelUpgrades() {
        for task in upgradeTasks.values { task.cancel() }
        upgradeTasks = [:]
    }

    // MARK: - opening a room

    /// One room's reads, built on demand.
    ///
    /// Built **per room and kept**, so going back to a room that was open a
    /// moment ago does not re-read seven endpoints; dropped by ``stop()``,
    /// because a route holds nothing.
    public func reads(for roomID: String) -> RoomsRoomModel {
        if let existing = byRoom[roomID] { return existing }
        let made = RoomsRoomModel(roomID: roomID, in: container, wait: wait)
        byRoom[roomID] = made
        return made
    }

    /// The open room's reads, or nil when no room is open.
    public var openReads: RoomsRoomModel? {
        openRoomID.map { reads(for: $0) }
    }

    /// Open a room, **idempotently**.
    ///
    /// Already-open is a no-op and that is the point: a pushed screen's
    /// `onAppear` may fire more than once for one push, and re-running this
    /// would put the tab strip back to `overview` under somebody reading the
    /// timers tab and re-issue the overview's reads. ``RoomsDetailScreen``
    /// used to dodge that by opening from `.task` instead, and review round 1
    /// was right that the two did not add up — `.task`'s own justification
    /// said a sheet can fire `onAppear` again, and `hold()`/`release()` were
    /// on that same `onAppear`. One mechanism now drives all four, and this
    /// is what makes it safe.
    ///
    /// A **fresh push** of the same room is a different thing from a repeated
    /// `onAppear`, and it does start on the overview: the pop destroyed the
    /// old screen's ``RoomsScreenHold``, which ran ``roomScreenGone(_:)``, so
    /// `openRoomID` is nil by the time the new screen opens the room and this
    /// runs in full.
    ///
    /// **And a cover is a third thing.** Review round 4's must: a sheet over
    /// the pushed room screen may fire that screen's `onDisappear` while it
    /// is still mounted, and until ``RoomsScreenHold`` the pair on those two
    /// callbacks ran ``close()`` between the two `onAppear`s — so this was not
    /// idempotent across a cover after all, and the uncover put the tab strip
    /// back to `overview` and re-issued the overview's reads. Nothing on
    /// either callback writes anything now.
    ///
    /// 1.5.0: `satellite` opens the room on its Satellites tab with that
    /// device open, and a room with no row of its own (nothing set up yet)
    /// starts on its Satellites tab, as the dashboard's drawer does.
    public func open(_ roomID: String, satellite: String? = nil, satellitesTab: Bool = false) {
        guard openRoomID != roomID else { return }
        openRoomID = roomID
        // A room the rooms read knows and the roster has no row for.
        let rowless = !rooms.contains { $0.roomID == roomID } && houseRoom(roomID) != nil
        tab = satellite != nil || satellitesTab || rowless ? .satellites : .overview
        openSatelliteID = satellite
        let reads = reads(for: roomID)
        reads.refresh(for: tab)
        version.refresh()
        houseRooms.refresh()
    }

    /// Open one satellite inside the Satellites tab, or nil for the list.
    public func openSatellite(_ id: String?) {
        if tab != .satellites { tab = .satellites }
        openSatelliteID = id
        if let id { reads(for: id).refreshDevice() }
    }

    /// No room is open: the screen that was drawing one has gone.
    ///
    /// **``openRoomID`` and nothing else**, which review round 3 narrowed it
    /// to. It used to put ``tab`` back to `overview` as well, and ``tab`` is
    /// what the room screen's body switches on — a `switch`'s branches are
    /// separate view identities, so a reset under a live drop-in call would
    /// have destroyed the row holding its sheet up. Starting a room on its
    /// overview is ``open(_:)``'s job.
    ///
    /// What this is for: ``received(_:)`` and
    /// ``RoomsRoomModel/followServerVolume(_:)`` go through ``openReads``,
    /// and a popped room's seven reads must not keep answering the house's
    /// pushes behind the roster.
    ///
    /// **A view calls ``roomScreenGone(_:)`` and not this**, which is this
    /// plus ``release()`` and a guard on *whose* screen went away. This is
    /// where the one line lives, because "no room is open" is a fact about
    /// the model and not about a screen — ``serverChanged()`` reaches the
    /// same state, inline, with eight other fields.
    public func close() {
        openRoomID = nil
    }

    /// The pushed screen for `roomID` is **gone** — destroyed, not covered.
    ///
    /// ### Why a view may not say this on `onDisappear`
    ///
    /// Review round 4's must, and the hazard class in NIGHT-RULES §3: a view
    /// that is *covered* — by the drop-in sheet this screen presents, or by a
    /// screen pushed on top of it — goes on receiving `onDisappear` while it
    /// is still mounted and still drawing. That is the whole reason
    /// ``holders`` is a count. So `onDisappear` cannot mean "gone", and the
    /// room screen used to put ``release()`` and ``close()`` on it:
    ///
    /// * ``release()`` took the count to **zero** — the room screen is the
    ///   only holder while it is up, ``RoomsView`` having released when the
    ///   room was pushed — and ``release()``'s deferral is one turn of the
    ///   main actor, not one that waits for the matching `onAppear`. So
    ///   ``stop()`` ran under the live sheet and ``stop()`` calls
    ///   ``DropInCallModel/abandon()``: the call was hung up, or the
    ///   microphone was left open in somebody's kitchen while the sheet said
    ///   it was live. Android's call survives its dialog going up, because
    ///   `PhoneDropinRow` keeps the client across it (`PhoneDropinCall.kt:68`)
    ///   and only `onDispose` ends it (`:124-127`) — a `Dialog` does not
    ///   leave the composition that remembers it.
    /// * ``close()`` cleared ``openRoomID``, so the uncover's `onAppear` found
    ///   ``open(_:)`` no longer a no-op and reset the tab strip.
    ///
    /// ``RoomsScreenHold`` is what says this instead: a `@State` object whose
    /// life is the screen's **identity**, so it is released when the screen is
    /// destroyed and not when it is covered. That is the same line Android's
    /// `DisposableEffect` is drawn on.
    ///
    /// The guard is on `roomID` because this arrives one hop late (see
    /// ``RoomsScreenHold``): a pop followed immediately by a push of another
    /// room must not have the old screen's departure close the new one's.
    public func roomScreenGone(_ roomID: String) {
        if openRoomID == roomID { close() }
        release()
    }

    /// Pick a tab, and read what it needs the first time it is shown.
    ///
    /// Reading per tab rather than all seven on open is the whole reason the
    /// tabs are separate reads: opening a room asks for the roster's own row,
    /// the version and the health document, and nothing else until a tab is
    /// looked at.
    public func select(_ tab: RoomsTab) {
        if tab != .satellites { openSatelliteID = nil }
        self.tab = tab
        openReads?.refresh(for: tab)
    }

    // MARK: - the tick

    /// A fresh payload landed: reset the extrapolation base when what it says
    /// about the songs has actually changed (`SatellitesScreen.kt:106`).
    ///
    /// Keyed on `(room, elapsed, title)` per room, as the Kotlin is. A key
    /// that includes anything that moves every read — a Wi-Fi rate, say —
    /// would reset the base every second and the clocks would never advance.
    private func rosterLanded() {
        let key = rooms.map { "\($0.roomID):\($0.nowPlaying?.elapsedSec ?? -1):\($0.nowPlaying?.song?.title ?? "")" }
            .joined(separator: "|")
        guard key != payloadKey else { return }
        payloadKey = key
        tickBaseMs = nowMs()
        extraSec = 0
    }

    /// Advance the song clocks. Public so a test can step the tick without a
    /// real second going by, and so the view's `TimelineView` is not the only
    /// thing that can.
    public func tick() {
        let now = nowMs()
        extraSec = max(0, Double(now - tickBaseMs) / 1000)
        // Written beside ``extraSec`` because the song clocks are not the only
        // thing that moves per second: every relative time and the timers
        // tab's remaining column read ``clockMs``, which reads this.
        tickedMs = now
    }

    private func restartTickLoop() {
        tickLoop?.cancel()
        let wait = self.wait
        tickLoop = Task { @MainActor [weak self] in
            while !Task.isCancelled {
                do { try await wait(Self.tickMs) } catch { return }
                guard let self else { return }
                self.tick()
            }
        }
    }

    // MARK: - lifecycle

    /// How many of this screen's views are on screen: the roster, and — once
    /// a room is **pushed** on top of it (D56) — that room's screen.
    ///
    /// ### Why a count and not a flag
    ///
    /// A pushed destination fires the covered view's `onDisappear` while that
    /// view stays in the hierarchy (``RoomsView``'s `visible` records the
    /// same fact for its own reason), so opening a room calls `onDisappear`
    /// on the roster and `onAppear` on the room — and **the order of the two
    /// is not guaranteed**. The screen used to stop the model in that
    /// `onDisappear`, which was right when the detail replaced the roster in
    /// place and is wrong now: it would drop `byRoom`, leave the event sink
    /// and stop the roster read the pushed screen is drawing from.
    ///
    /// "Stop unless a room is pushed" cannot be made safe, because either
    /// order can be the one that runs. A count can: whichever way round the
    /// two callbacks arrive, the number never passes through zero while
    /// something is on screen, and it reaches zero exactly when nothing is.
    /// Leaving Rooms while a room is open fires both, and the model stops.
    private var holders = 0

    /// A view of this screen appeared. Starts the model the first time.
    public func hold() {
        holders += 1
        pendingStop?.cancel(); pendingStop = nil
        if !onScreen { start() }
    }

    /// A view of this screen went away. Stops the model when it was the last.
    ///
    /// **The stop waits one turn of the main actor**, and that is not
    /// belt-and-braces. Popping a room fires the room screen's
    /// `onDisappear` and the roster's `onAppear`, and in the order where the
    /// room's goes first the count passes through zero for the length of a
    /// callback — long enough, without this, to drop every per-room read and
    /// hang up a live call for an animation. One hop is enough: both
    /// callbacks are already on the main actor. In the other order the count
    /// never reaches zero and this costs an empty task.
    public func release() {
        holders = max(0, holders - 1)
        guard holders == 0 else { return }
        pendingStop?.cancel()
        pendingStop = Task { @MainActor [weak self] in
            guard let self, self.holders == 0 else { return }
            self.stop()
        }
    }

    private var pendingStop: Task<Void, Never>?

    /// How many views are holding this model up. Read by the tests.
    public var holderCount: Int { holders }

    /// The phone's drop-in call, once something has built one (D54).
    ///
    /// Held **here** and not in the row or the sheet that starts it, for this
    /// screen's standing rule — a view that holds the request loses it when
    /// the view goes away — and because a call has to survive a tab change
    /// and a scroll. One per screen, not one per room: the core's
    /// `initiator_busy` is per phone (`phone_dropin.py:88-89`), so a second
    /// call is a refusal, not a second model.
    ///
    /// **The app builds it, this package does not.** ``DropInCallModel``
    /// needs an `AVAudioEngine`, an `AVAudioSession` and the microphone
    /// prompt, all three iOS-only and none of them compiled where this
    /// package's tests run; a factory here would have to be `#if os(iOS)` and
    /// then the model would be untestable on the Mac. So ``RoomsDropInRow``
    /// builds it and hands it over, and what lives here is the lifetime.
    public private(set) var call: DropInCallModel?

    public func adopt(call: DropInCallModel) { self.call = call }

    public func start() {
        onScreen = true
        if eventSink == nil {
            eventSink = container.onStateEvent { [weak self] event in
                Task { @MainActor in self?.received(event) }
            }
        }
        roster.refresh()
        houseRooms.refresh()
        version.refresh()
        capabilities.refresh()
        restartTickLoop()
    }

    /// The app came back to the front: read the rooms again (on focus).
    public func cameToFront() {
        guard onScreen else { return }
        roster.refresh()
        houseRooms.refresh()
    }

    /// The screen is gone: every read stops, the tick stops, the per-room
    /// reads are dropped and **a drop-in call ends**. "A route holds nothing"
    /// (`Pagination.swift`), and coming back re-reads.
    ///
    /// The call ends because Android's does: its dialog hangs up on dispose,
    /// "Safety net: tear the call down if this UI ever leaves composition"
    /// (`PhoneDropinCall.kt:124-127`). A room's microphone left open because
    /// somebody tapped another tab is the one outcome this socket's whole
    /// tier exists to prevent.
    public func stop() {
        onScreen = false
        // **First**, as in ``serverChanged()``: a write still in flight when
        // the screen goes (a timer's DELETE, an announce) must fail
        // ``stillHome(_:)`` when it lands. Otherwise its follow-up re-read
        // runs on a screen nobody is looking at, and `reads(for:)` rebuilds
        // the room `byRoom` just dropped, with live reads joined to the
        // container, all for a stopped model. Android's write runs in the
        // screen's `rememberCoroutineScope`, which dies with it.
        houseEpoch += 1
        // ``DropInCallModel/abandon()`` and **not** `reset()`: the room is
        // told the call is over. `reset()` drops the socket silently, and the
        // room's end then stays open until the core's silence timeout — which
        // is the opposite of what the sentence above claims this does. Review
        // round 1 found it; Android's net sends the frame too
        // (`PhoneDropinCall.kt:125-127`).
        call?.abandon()
        tickLoop?.cancel(); tickLoop = nil
        volumeDebounce?.cancel(); volumeDebounce = nil
        cancelUpgrades()
        if let eventSink {
            container.removeStateEventSink(eventSink)
            self.eventSink = nil
        }
        roster.stop()
        houseRooms.stop()
        version.stop()
        capabilities.stop()
        for reads in byRoom.values { reads.stop() }
        byRoom = [:]
    }

    /// A push arrived. The roster filters by type itself, exactly as the web
    /// hooks do; nothing ever sends a narrower subscription.
    ///
    /// **Nothing happens while the screen is gone.** stop() leaves the
    /// container's registry, so in the app no push reaches a model that is not
    /// on screen — but the reads it holds would answer one if anything else
    /// ever called this, and a stopped screen that re-reads the roster is a
    /// request nobody is going to look at. MusicModel keeps the same flag
    /// for the same reason.
    public func received(_ event: StateEvent) {
        guard onScreen else { return }
        roster.received(event)
        houseRooms.received(event)
        openReads?.received(event)
    }

    /// The app moved house. Everything here is the old house's — the room ids
    /// most of all, since two houses can both have a `kitchen`.
    public func serverChanged() {
        // **First**, so every task already in flight fails ``stillHome(_:)``
        // from here on, whatever order its continuation runs in.
        houseEpoch += 1
        volumeDebounce?.cancel(); volumeDebounce = nil
        // A call to the old house's `kitchen` is a call to a room this phone
        // is no longer in a position to be in, and both houses can have one.
        // `abandon()` rather than `reset()`, for ``stop()``'s reason: the
        // socket is still the OLD house's and still open, so the old room is
        // told rather than left listening to nobody.
        call?.abandon()
        call = nil
        openRoomID = nil
        tab = .overview
        openSatelliteID = nil
        cancelUpgrades()
        upgradeRuns = [:]
        broadcastDraft = ""
        broadcasting = false
        payloadKey = ""
        tickBaseMs = nowMs()
        extraSec = 0
        for reads in byRoom.values { reads.stop() }
        byRoom = [:]
        roster.serverChanged()
        houseRooms.serverChanged()
        version.serverChanged()
        capabilities.serverChanged()
    }

    // MARK: - toasts

    public func takeToast() -> String? {
        defer { toast = nil }
        return toast
    }

    /// The one writer of ``toast``, so every write says something and a
    /// silent failure cannot happen by omission.
    func say(_ said: String) { toast = said }

    public func setToast(_ said: String?) { toast = said }

}

/// What the roster draws (`SatellitesScreen.kt:152-159`), as one value.
public enum RoomsListContent: Equatable, Sendable {
    case loading
    /// The read failed and there is nothing to show instead. A failure with
    /// rows already on screen is **not** this: ``ApiRead`` keeps its last
    /// value, and blanking a roster over one bad response is worse than
    /// showing one a few seconds old.
    case failed(String)
    /// The house has no rooms at all.
    case empty
    case rooms([RoomsSatellite])
}

/// The seven tabs of a room's detail (`SatTab`, `SatelliteDetail.kt:60`).
///
/// Android's are **icon-only** ("the 7 labels overflow narrow widths"); here
/// they carry words, because an icon-only tab with no label is a VoiceOver
/// dead end and the same seven labels fit a control that wraps. Recorded in
/// DECISIONS.
public enum RoomsTab: String, Equatable, Sendable, CaseIterable, Identifiable {
    case overview
    /// 1.5.0: the room's satellites, each one's own controls inside it.
    case satellites
    case sessions
    case conversations
    case recentlyPlayed
    case notes
    case timers
    case settings

    public var id: String { rawValue }

    public var label: String {
        switch self {
        case .overview: return RoomsStrings.tabOverview
        case .satellites: return RoomSatelliteWords.tab
        case .sessions: return RoomsStrings.tabSessions
        case .conversations: return RoomsStrings.tabConversations
        case .recentlyPlayed: return RoomsStrings.tabRecentlyPlayed
        case .notes: return RoomsStrings.tabNotes
        case .timers: return RoomsStrings.tabTimers
        case .settings: return RoomsStrings.tabSettings
        }
    }
}

/// One room's reads, and the small amount of state that belongs to the room
/// rather than to the screen.
///
/// Each read is built once and refreshed when its tab is shown. The drafts
/// (the announce field, the quiet-hours times, a volume mid-drag) live here
/// rather than in a row for the rule that cost this track a bug: **a lazy row
/// never holds a `Task`**, and the state a write reads has to outlive the row
/// that started it.
@MainActor
@Observable
public final class RoomsRoomModel {

    public let roomID: String

    public let health: ApiRead<RoomsHealthDoc>
    public let config: ApiRead<RoomsConfigResponse>
    public let quietHours: ApiRead<RoomsQuietHours>
    public let sessions: ApiRead<[RoomsSession]>
    public let conversations: ApiRead<[RoomsTurn]>
    public let notes: ApiRead<[RoomsNote]>
    public let timers: ApiRead<[RoomsTimer]>
    public let played: ApiRead<[RoomsPlayed]>

    /// What is typed into this room's announce field.
    public var announceDraft = ""

    /// The level the slider is showing, once it has been touched. Nil means
    /// "follow the server", which is what the roster's `volume` says
    /// (`SatOverviewTab.kt:251`).
    public internal(set) var volumeDraft: Int?

    /// A drag that has not been committed yet: while this is true the slider
    /// does **not** follow the server, or a spoken "turn it up" halfway
    /// through a drag would fight the thumb.
    public internal(set) var volumeDirty = false

    /// The switch's optimistic position, nil while it follows the roster
    /// (`SatOverviewTab.kt:400`).
    public internal(set) var timerScopeOverride: Bool?

    /// Which quiet-hours mode is selected but not yet saved, and the two
    /// times. `custom` is the only mode that needs the fields, which is why
    /// picking it saves nothing on its own (`SatQuietHours.kt:150-152`).
    public var quietModeDraft: String?
    public var quietStartDraft = "22:00"
    public var quietEndDraft = "07:00"

    /// The conversations tab's search box.
    public var searchDraft = ""

    /// Sessions whose turns are expanded, and turns whose answer is.
    public var openSessions: Set<String> = []
    public var expandedTurns: Set<Int64> = []

    /// Rows added to the library this visit — the row only truly drops off
    /// once the download lands (`SatHistoryTabs.kt:264`).
    public internal(set) var queuedAdds: Set<Int64> = []

    /// Which write is in flight, so one control at a time can be disabled
    /// without a flag per control.
    public internal(set) var busy: String?

    /// Timers whose DELETE is in flight, so a second tap on the same row does
    /// not send a second DELETE — the double-tap guard Home's timers needed.
    public internal(set) var cancelling: Set<Int64> = []

    private var refreshed: Set<RoomsTab> = []

    // MARK: the pending poll's inputs

    /// The history tabs of this room that are on screen now — `sessions`,
    /// `conversations` or, for a moment during a switch between them, both.
    /// Android's poll lives in exactly those two composables
    /// (`RefreshWhilePending`, `SatHistoryTabs.kt:75` and `:254`), so they are
    /// what "visible" means; nothing else on the screen keeps it running.
    ///
    /// This and the three below are the poll's bookkeeping, which no view
    /// draws — `@ObservationIgnored`, so a tab appearing or a tick starting
    /// does not invalidate whatever happens to read this model.
    @ObservationIgnored private var historyShowing: Set<RoomsTab> = []

    /// Whether the app is in front. Android's poll runs inside
    /// `repeatOnLifecycle(STARTED)` (6df97968), so it stops in the background
    /// and starts over — a fresh three seconds, then a read — on the way back.
    @ObservationIgnored private var inForeground = true

    /// The poll, while it runs, and the number it was started under.
    @ObservationIgnored private var poll: Task<Void, Never>?
    @ObservationIgnored private var pollEpoch = 0

    private let wait: @Sendable (Int64) async throws -> Void
    private let serverKey: @Sendable () -> String

    public init(
        roomID: String,
        in container: AppContainer,
        wait: @Sendable @escaping (Int64) async throws -> Void = {
            try await Task.sleep(for: .milliseconds($0))
        }
    ) {
        self.roomID = roomID
        let client = container.client
        let room = roomID
        let store = container.store
        self.wait = wait
        self.serverKey = { store.serverURL }
        self.health = ApiRead(in: container) {
            // `runCatching{}.getOrNull()` on Android (`SatOverviewTab.kt:82`):
            // a health read that fails is "nothing to say", not an error on
            // the overview. Here the failure stays in ``ApiRead/error`` and
            // the rules read `data == nil` the same way, so the screen does
            // not grow an error state Android does not have.
            try await client.get(RoomsApi.health(room), as: RoomsHealthDoc.self)
        }
        self.config = ApiRead(in: container) {
            try await client.get(RoomsApi.config(room), as: RoomsConfigResponse.self)
        }
        self.quietHours = ApiRead(in: container) {
            try await client.get(RoomsApi.quietHours(room), as: RoomsQuietHours.self)
        }
        self.sessions = ApiRead(in: container) {
            try await client.get(RoomsApi.sessions(room), as: [RoomsSession].self)
        }
        self.conversations = ApiRead(in: container) { @MainActor in
            // **Keyed to the house it was asked of**, checked after the await.
            // This read is the one the pending poll repeats every three
            // seconds, so it is the one most likely to be in flight when the
            // phone moves house — and the room ids are the same words in
            // both houses. An answer that comes back after the move is
            // dropped rather than written over this room's list.
            //
            // **On the main actor**, which is the point of the annotation:
            // ``ApiRead``'s `run` is main-actor code awaiting this closure, so
            // the check below and `run`'s write of `data` are one main-actor
            // step with no suspension between them. Without it the check ran
            // off the main actor and a switch landing in the hop back could
            // still write one stale list.
            //
            // Nothing here refills the list. A screen that moved house goes
            // through ``RoomsModel/serverChanged()``, which stops this model
            // and drops it — the next room opened is a new model with its own
            // first read. A read still joined to the container's registry is
            // re-read by ``ApiRead/serverChanged()`` when the shell announces
            // the move.
            let asked = store.serverURL
            let turns = try await client.get(RoomsApi.conversations(room), as: [RoomsTurn].self)
            guard store.serverURL == asked else { throw CancellationError() }
            return turns
        }
        self.notes = ApiRead(in: container) {
            try await client.get(RoomsApi.notes(room), as: [RoomsNote].self)
        }
        self.timers = ApiRead(in: container) {
            try await client.get(RoomsApi.timers(room), as: [RoomsTimer].self)
        }
        self.played = ApiRead(in: container) {
            try await client.get(RoomsApi.recentlyPlayed(room), as: [RoomsPlayed].self)
        }
        // A landed list is what can start the poll (a turn became pending)
        // or end it (the last one settled) — Android's `LaunchedEffect`
        // keyed on `satAnyPending(turns)`.
        self.conversations.onValue = { [weak self] in self?.followPending() }
    }

    /// Read what `tab` needs, the first time it is shown.
    ///
    /// The overview's health read is made when the room is opened, because the
    /// `reboot needed` pill is on the first screen a person sees.
    public func refresh(for tab: RoomsTab) {
        let first = refreshed.insert(tab).inserted
        guard first else { return }
        switch tab {
        case .overview: health.refresh()
        case .satellites: break
        case .sessions:
            sessions.refresh()
            // The sessions tab shows each session's own turns, so it needs
            // both reads (`SatHistoryTabs.kt:62-70`).
            conversations.refresh()
        case .conversations: conversations.refresh()
        case .recentlyPlayed: played.refresh()
        case .notes: notes.refresh()
        case .timers: timers.refresh()
        case .settings:
            quietHours.refresh()
            config.refresh()
        }
    }

    /// The reads one satellite's view needs, the first time it is opened:
    /// its health document and its settings (this model is keyed by the
    /// satellite's own id, contract §8).
    public func refreshDevice() {
        if refreshed.insert(.overview).inserted { health.refresh() }
        if !deviceConfigRead {
            deviceConfigRead = true
            config.refresh()
        }
    }

    @ObservationIgnored private var deviceConfigRead = false

    /// The quiet-hours mode on screen: the draft, else the server's, else the
    /// house's (`SatQuietHours.kt:118`).
    public var quietMode: String { quietModeDraft ?? quietHours.data?.mode ?? "house" }

    /// The switch's position: the optimistic override, else the roster's.
    public func timerScopeOn(_ room: RoomsSatellite?) -> Bool {
        timerScopeOverride ?? room?.timersOwnOnly ?? false
    }

    /// The level to draw, and whether there is a level worth printing
    /// (`SatOverviewTab.kt:231-294`).
    ///
    /// `known` is Android's `known || touched` (`:291-295`) and **not** "the
    /// server reported a level": a board that has never reported one is still
    /// told to move the slider (``RoomsStrings/volumeHelp(room:levelKnown:online:)``),
    /// and a read-out that stayed at `unknown` while the thumb moved would
    /// contradict that instruction. ``volumeDraft`` is non-nil exactly once
    /// the slider or a nudge has been used, which is `touched`. The help line
    /// still takes the server's own answer — `roomsVolumeLevel(room) != nil` —
    /// because what it says is whether this board reports its level at all.
    public func volumeLevel(_ room: RoomsSatellite?) -> (level: Int, known: Bool) {
        let server = room.flatMap { roomsVolumeLevel($0) }
        if let draft = volumeDraft { return (draft, true) }
        return (server ?? 50, server != nil)
    }

    /// A fresh roster landed: follow the server's level again unless a drag
    /// is in flight (`SatOverviewTab.kt:251`).
    public func followServerVolume(_ room: RoomsSatellite?) {
        guard !volumeDirty, let level = room.flatMap({ roomsVolumeLevel($0) }) else { return }
        volumeDraft = level
    }

    /// A fresh roster landed: drop the timer-scope override once the server
    /// has caught up to it (`SatOverviewTab.kt:415-417`,
    /// `LaunchedEffect(s.timers_own_only) { if (!busy && override == s.timers_own_only) override = null }`).
    ///
    /// Without this half the optimistic value is permanent: ``timerScopeOn``
    /// prefers the override, so a change made from the dashboard or another
    /// phone — or a PUT the core later reverts — could never move the switch
    /// again while the screen is up. The override is dropped only when it
    /// **agrees** with the roster, so a roster that landed mid-write does not
    /// flick the switch back under the finger.
    public func followServerTimerScope(_ room: RoomsSatellite?) {
        guard busy == nil, let on = room?.timersOwnOnly, timerScopeOverride == on else { return }
        timerScopeOverride = nil
    }

    /// The conversations tab's filtered turns and its `"2 of 7"` count.
    public var searchResults: (turns: [RoomsTurn], shown: Int, total: Int) {
        let all = conversations.data ?? []
        let kept = roomsSearchTurns(all, query: searchDraft)
        return (kept, kept.count, all.count)
    }

    public func received(_ event: StateEvent) {
        // Only the reads that can change without this phone asking. The
        // history tabs are read when they are opened and not on a push: a
        // conversation list that re-sorted under a finger while somebody read
        // it is worse than one a tap refreshes. The one exception is the
        // pending poll below, which is Android's and is not a push.
        timers.received(event)
        health.received(event)
    }

    // MARK: - the pending poll

    /// A history tab of this room came on screen (`true`) or left it.
    /// Called by the tab's view, which is the only thing that knows.
    public func historyOnScreen(_ tab: RoomsTab, _ shown: Bool) {
        if shown {
            historyShowing.insert(tab)
        } else {
            historyShowing.remove(tab)
        }
        followPending()
    }

    /// The app came to the front (`true`) or went to the background.
    public func appInForeground(_ front: Bool) {
        guard front != inForeground else { return }
        inForeground = front
        followPending()
    }

    /// Whether the poll is running — for a test, and for nothing else.
    public var pollingPending: Bool { poll != nil }

    /// While a turn is still waiting for its answer, read the history again
    /// every ``roomsPendingPollMs`` (`RefreshWhilePending`,
    /// `SatHistoryTabs.kt:227-243`): only while a history tab of this room is
    /// on screen, only in the foreground, and only until no turn in the read
    /// is pending.
    ///
    /// A poll that is already running is **left running** while the answer
    /// stays yes, as Android's effect is not re-launched while its key
    /// (`pending`) holds — so a list that lands every three seconds does not
    /// push the next read another three seconds away each time.
    func followPending() {
        let wanted = !historyShowing.isEmpty && inForeground && roomsAnyPending(conversations.data)
        guard wanted else {
            stopPoll()
            return
        }
        guard poll == nil else { return }
        pollEpoch += 1
        let epoch = pollEpoch
        let house = serverKey()
        let wait = self.wait
        poll = Task { @MainActor [weak self] in
            while true {
                do {
                    try await wait(roomsPendingPollMs)
                } catch {
                    return
                }
                // **After the await, check whose poll this still is**: the
                // tab may have gone, the app may be in the background, and
                // the phone may be in another house — where a `kitchen` is a
                // different room. Any of those and this tick reads nothing.
                guard let self, !Task.isCancelled, self.pollEpoch == epoch else { return }
                guard self.serverKey() == house else {
                    // This poll was the old house's. Asked again at once, so
                    // a pending turn that has already landed from the new
                    // house starts a poll of its own instead of waiting for
                    // the next list that happens to arrive.
                    self.stopPoll()
                    self.followPending()
                    return
                }
                self.conversations.refresh()
            }
        }
    }

    private func stopPoll() {
        pollEpoch += 1
        poll?.cancel()
        poll = nil
    }

    public func stop() {
        stopPoll()
        health.stop()
        config.stop()
        quietHours.stop()
        sessions.stop()
        conversations.stop()
        notes.stop()
        timers.stop()
        played.stop()
    }
}
