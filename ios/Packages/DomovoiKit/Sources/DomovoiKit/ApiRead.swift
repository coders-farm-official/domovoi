import Foundation
import Observation

/// One read of the server, with its refresh policy — the port of
/// `net/ApiHooks.kt`'s `rememberApi` (73 lines, read at `6ff79c0e`).
///
/// Home has **no endpoint**. There is no `/api/home`; the screen is seven
/// independent reads composed client-side (`HomeScreen.kt:84`), and each one
/// answers, fails and refreshes on its own. This type is one of those reads.
/// Resist giving the screen a single `HomeState` that goes
/// loading/loaded/failed: it would lose the property that the rooms failing
/// does not blank the timers (map §10.1).
///
/// ### The five behaviours the Kotlin has that this copies
///
/// 1. **The server URL is an implicit key.** `rememberApi`'s
///    `LaunchedEffect(app.prefs.serverUrl.value, tick, *keys)` re-reads
///    everything on a switch. Here that is ``serverChanged()``, and what
///    calls it is ``AppContainer/onServerChange(_:)``, which this read joins
///    in its own initialiser — so the key belongs to the read rather than to
///    a line in whichever view happened to build it. It did not, once, and
///    the consequence was Home showing the previous house's name.
/// 2. **`loading` is only true while there is no data yet**
///    (`loading = data == null`). A refresh of a section that already has
///    rows never shows a spinner.
/// 3. **A failure does not clear ``data``.** See the next heading; this is
///    the one that needed a decision rather than a transcription.
/// 4. **``refresh()`` cancels an in-flight fetch.** `tick++` re-keys the
///    effect, which cancels it, so two refreshes in quick succession mean one
///    request.
/// 5. **``answered`` is the screen's own predicate**, not the hook's:
///    `!loading && (data != null || error != null)` (`HomeScreen.kt:106`). It
///    separates "has not come back yet" from "came back empty", and it is why
///    sections can say they are checking rather than lying.
///
/// ### A failed read keeps its last value — ported, deliberately
///
/// Android never clears `data` on error, so "stale and silent" is the default
/// failure of every section that has succeeded once (map §10.4). **iOS keeps
/// that**, for one reason: a push-driven screen whose section blanks on a
/// momentary failure is worse than one that shows a reading a few seconds
/// old, and a `Result` would make the two indistinguishable to the view.
///
/// What iOS adds is that ``data`` and ``error`` are **both** readable at once
/// and ``isStale`` says so in one word, so a section *can* mark itself.
/// Nothing in this batch renders that mark: Home's header reads no section
/// data. The sections that will is listed as an open item in
/// `design-notes/ios/I1D1-REPORT.md` rather than described here as somebody
/// else's job.
@MainActor
@Observable
public final class ApiRead<Value: Sendable> {

    /// The last value that arrived, kept across a later failure.
    public private(set) var data: Value?

    /// True only while there has never been a value.
    public private(set) var loading = true

    /// The last failure's message, cleared by the next success.
    public private(set) var error: String?

    /// `HomeScreen.kt:106`'s `answered()`.
    public var answered: Bool { !loading && (data != nil || error != nil) }

    /// Whether this read has answered at all (a value or a failure) since it
    /// was made or last ``reset()`` — unlike ``answered``, it stays true
    /// while a later refresh is out. For a view that must not blank on every
    /// re-read of a route that keeps failing (an older core's 404).
    public private(set) var everAnswered = false

    /// There is a value, and the newest attempt to replace it failed.
    public var isStale: Bool { data != nil && error != nil }

    /// How many requests this read has actually made, for a test that has to
    /// say "and nothing else was asked".
    public private(set) var fetches = 0

    /// Which request (its number in ``fetches``) produced ``data``, or 0 with
    /// none. A caller that marked "after this point" compares against it: a
    /// value from a request started before the mark is older than the mark
    /// whenever it lands.
    public private(set) var landedFetch = 0

    /// When ``data`` last arrived, on ``clock``'s scale, or nil while it
    /// never has.
    ///
    /// Android's `satsAt` / `timersAt` (`HomeScreen.kt:146`) are
    /// `remember(sats.data) { System.currentTimeMillis() }` — **composition**
    /// timestamps keyed on the data *object*, so they move when a read
    /// returns and not when one fails. This is the same fact, stamped where
    /// the value is assigned rather than where a view happens to recompose.
    ///
    /// The clock is monotonic, not wall-clock, which is where this
    /// deliberately differs from Android: the ages it feeds decide whether a
    /// reconnect re-reads (``homeFreshMs``), and a wall clock that jumps
    /// while the app is suspended would skip or double that window. It is the
    /// same reason ``StateSocket``'s budget is monotonic.
    public private(set) var dataAt: Int64?

    /// When this read was **first asked**, on ``clock``'s scale, or nil while
    /// it never has been.
    ///
    /// This is the other half of what `remember(sats.data)` holds. Android's
    /// `satsAt` is a composition timestamp keyed on the data *object*, and on
    /// the first composition that object is `null` — so the stamp it takes is
    /// the **mount instant**, not "infinitely long ago". A read that has been
    /// asked and has not come back yet is therefore as old as the mount, which
    /// is what makes the socket's first open a no-op (``homeFreshMs``).
    ///
    /// Stamped in ``refresh()`` and never moved again, so a retry of a read
    /// that has still never produced a value does not make it look fresher
    /// than it is.
    public private(set) var firstAttemptAt: Int64?

    /// How long ago this read last produced a value — or, while it never has,
    /// how long ago it was **first asked**.
    ///
    /// `Int64.max` is kept for the one case that really is unbounded: a read
    /// that has not been asked at all. "The read has not come back yet" is not
    /// "the read is infinitely old", and treating the two the same is what
    /// made the socket's first open repeat the mount's own rooms and timers
    /// reads — nine requests on a cold open where Android makes seven.
    public func dataAgeMs(now: Int64? = nil) -> Int64 {
        guard let since = dataAt ?? firstAttemptAt else { return .max }
        return max(0, (now ?? clock()) - since)
    }

    /// Run when a value lands, **in the read's own success path**.
    ///
    /// The one consumer today is Home's server-clock offset, which Android
    /// recomputes with `remember(timers.data)` — keyed on the data object, so
    /// it moves when a read returns and not when one fails. That is this hook,
    /// exactly: there is no second mechanism for a view to remember to call,
    /// which is how the offset came to have no caller at all.
    ///
    /// Deliberately not `public`: it is a wiring point for a model in this
    /// module, not an API a screen should reach for. A screen that wants to
    /// know a read landed observes ``data``.
    var onValue: (@MainActor () -> Void)?

    private let fetch: @Sendable () async throws -> Value
    private let base: @Sendable () -> String
    private let clock: @Sendable () -> Int64
    private let eventTypes: Set<String>
    private var inFlight: Task<Void, Never>?
    private var lastBase: String?

    /// Bumped by ``identityChanged()``: a fetch started before it lands on a
    /// different number and is dropped, even if its task ignored the cancel.
    private var generation = 0

    /// Asked for and not stopped: what an identity change reads again.
    private var active = false

    /// The container this read is keyed against, and its ticket, so
    /// ``stop()`` can leave again. A read that could only join would keep a
    /// closure on the container for every read any screen ever built.
    private let keyedTo: AppContainer?
    private var serverSink: Int?

    /// A read of `container`'s server, **keyed to its address**.
    ///
    /// This is the initialiser to use. It is the one that does what
    /// `rememberApi` does for free: joining
    /// ``AppContainer/onServerChange(_:)`` here means the key is a property
    /// of having been built, not of somebody remembering a line in a view.
    /// See that method for what went wrong when it was the latter.
    ///
    /// - Parameters:
    ///   - container: whose `store.serverURL` is the key, and whose registry
    ///     this read joins.
    ///   - eventTypes: the pushes that mean "re-read this". Every consumer
    ///     filters by `type` client-side, exactly as the web hooks do; nothing
    ///     ever sends a narrower subscription (map §1.2).
    ///   - fetch: the request. It must not swallow its own errors — the
    ///     message is what ``error`` holds.
    public convenience init(
        in container: AppContainer,
        eventTypes: Set<String> = [],
        clock: @Sendable @escaping () -> Int64 = TokenHealth.monotonicMs,
        fetch: @Sendable @escaping () async throws -> Value
    ) {
        // Keyed to the lesser identity too (``PersonScope/Part/reader``): what
        // it holds was read as another asker at this house.
        self.init(in: container, identity: .reader, eventTypes: eventTypes, clock: clock, fetch: fetch)
    }

    /// A read of `container`'s server whose answer depends on **who asks**:
    /// a private chat list (`identity: .person`: a private chat is the
    /// device's and its person's), say. Besides the address it is keyed to that part of
    /// ``AppContainer/personScope``: when it moves, what the read holds is
    /// forgotten in the same turn (``identityChanged()``), before anything can
    /// draw it, and read again if it was in use. Nil: keyed by address only.
    public convenience init(
        in container: AppContainer,
        identity: PersonScope.Part?,
        eventTypes: Set<String> = [],
        clock: @Sendable @escaping () -> Int64 = TokenHealth.monotonicMs,
        fetch: @Sendable @escaping () async throws -> Value
    ) {
        let store = container.store
        self.init(
            base: { store.serverURL },
            eventTypes: eventTypes,
            keyedTo: container,
            clock: clock,
            fetch: fetch
        )
        if let identity {
            container.personScope.observe(self, on: identity) { read in read.identityChanged() }
        }
    }

    /// Who the requests are made as changed (``PersonScope``): nothing read
    /// under the old identity survives. The value, its error and its age go
    /// now, synchronously; a read in flight is cancelled and, should its
    /// fetch answer anyway, dropped (``generation``); and a read still in use
    /// asks again, under the new identity. A stopped read stays empty until
    /// its screen asks.
    ///
    /// Stopping does not take a read off this signal (unlike the address
    /// key): a screen covered by a pushed one is stopped, and is exactly the
    /// screen that would show the old asker's rows when uncovered.
    public func identityChanged() {
        reset()
        if active { refresh() }
    }

    /// Forget everything this read holds, now: the value, its error, its age
    /// and the server it came from; a read in flight is cancelled and, should
    /// it answer anyway, dropped (``generation``). Asks for nothing — the
    /// caller decides whether to read again (R7-APP2-1).
    public func reset() {
        generation += 1
        inFlight?.cancel()
        inFlight = nil
        data = nil
        landedFetch = 0
        error = nil
        dataAt = nil
        dataBase = nil
        loading = true
        everAnswered = false
    }

    /// The address ``data`` was read from, or nil with no data. A write
    /// driven by a row of it goes only there (`onlyTo:`), never to whatever
    /// server is active by the time it is tapped (R7-APP2-1).
    public private(set) var dataBase: String?

    /// A read over a `base` of the caller's own, for a test that drives the
    /// address by hand.
    ///
    /// **Not keyed to anything** unless `keyedTo` is given: a read built this
    /// way is re-keyed only by whoever built it. Prefer ``init(in:eventTypes:fetch:)``
    /// anywhere there is a container.
    ///
    /// - Parameters:
    ///   - base: the saved server's address, the implicit key.
    public init(
        base: @Sendable @escaping () -> String,
        eventTypes: Set<String> = [],
        keyedTo: AppContainer? = nil,
        clock: @Sendable @escaping () -> Int64 = TokenHealth.monotonicMs,
        fetch: @Sendable @escaping () async throws -> Value
    ) {
        self.base = base
        self.eventTypes = eventTypes
        self.fetch = fetch
        self.keyedTo = keyedTo
        self.clock = clock
        // Last, because it captures `self`.
        joinTheServerKey()
    }

    /// Join ``AppContainer/onServerChange(_:)``, once, if there is a
    /// container and this read is not on it already.
    ///
    /// Weakly, so that a read whose screen has gone is not kept alive by the
    /// container — the leak a review found in the network sinks, which this
    /// registry is the other instance of.
    private func joinTheServerKey() {
        guard serverSink == nil, let keyedTo else { return }
        serverSink = keyedTo.onServerChange { [weak self] in
            Task { @MainActor in self?.serverChanged() }
        }
    }

    /// Read it now, cancelling any read in flight.
    public func refresh() {
        // Re-join if ``stop()`` took this read off the registry and its screen
        // has come back. A read that is being used is a read that has to be
        // re-keyed, and SwiftUI does not promise that `@State` dies on every
        // disappearance — a tab switch may keep it.
        joinTheServerKey()
        let address = base()
        // Another address: the old one's value is never shown under it, not
        // while this read is out and not after it fails (``isStale`` would
        // otherwise read the last house's rows as merely stale; R7-APP2-1).
        if let last = lastBase, ServerCredentials.normalize(last) != ServerCredentials.normalize(address) {
            reset()
        }
        lastBase = address
        inFlight?.cancel()
        active = true
        loading = data == nil
        fetches += 1
        if firstAttemptAt == nil { firstAttemptAt = clock() }
        let asked = generation
        let number = fetches
        inFlight = Task { @MainActor [weak self] in
            await self?.run(asked, from: address, number: number)
        }
    }

    /// Re-read if the saved server is not the one the last read was for.
    ///
    /// Separate from ``refresh()`` because the Kotlin's key is the *value*,
    /// not the event: a `LaunchedEffect` keyed on a URL that has not changed
    /// does not re-run. A caller that shouts "the server changed" on every
    /// redraw would otherwise re-read seven endpoints every frame.
    ///
    /// **Called by ``AppContainer/serverAddressChanged()``**, which
    /// ``ShellModel/refresh()`` fires, for every read that joined
    /// ``AppContainer/onServerChange(_:)`` — which is every read built with
    /// ``init(in:eventTypes:fetch:)``. It used to say a caller existed and
    /// have none.
    public func serverChanged() {
        guard lastBase != base() else { return }
        refresh()
    }

    /// A push arrived. Re-reads when its type is one of ``eventTypes`` and
    /// does nothing otherwise.
    public func received(_ event: StateEvent) {
        guard eventTypes.contains(event.type) else { return }
        refresh()
    }

    /// Stop: the screen is going away. A read with a task still in flight
    /// would otherwise keep a request alive after its reader is gone, which
    /// is what `rememberApi`'s state dying with the composable does for free.
    public func stop() {
        active = false
        inFlight?.cancel()
        inFlight = nil
        if let serverSink {
            keyedTo?.removeServerChangeSink(serverSink)
            self.serverSink = nil
        }
    }

    private func run(_ asked: Int, from address: String, number: Int) async {
        // A read cancelled **before its task ever ran** asks for nothing.
        // `refresh()` then `stop()` in one turn of the main actor (a write's
        // re-read as its screen goes away) used to start the request anyway:
        // nothing between here and the session looks at cancellation, so it
        // went on the wire for a reader that was already gone, and in the
        // tests it landed in the next case's request log.
        guard !Task.isCancelled else { return }
        do {
            let value = try await fetch()
            // A cancelled fetch must not publish: `refresh()` cancels the
            // task, but a `fetch` that ignores cancellation can still return.
            // Android gets this for nothing — `LaunchedEffect` re-keying
            // cancels the coroutine and `CancellationException` is rethrown
            // (`ApiHooks.kt:46`) — so the explicit check is the same rule.
            guard !Task.isCancelled, asked == generation else { return }
            data = value
            landedFetch = number
            dataBase = address
            dataAt = clock()
            error = nil
            loading = false
            everAnswered = true
            onValue?()
            return
        } catch is CancellationError {
            return
        } catch let trouble {
            guard !Task.isCancelled, asked == generation else { return }
            error = message(of: trouble)
            everAnswered = true
        }
        loading = false
    }

    /// Kotlin's `e.message ?: "request failed"`.
    private func message(of error: any Error) -> String {
        // The house's sentence, never a status or a body (core-0090).
        if let domovoi = error as? DomovoiError { return loadErrorText(domovoi) }
        let text = (error as? LocalizedError)?.errorDescription ?? "\(error)"
        return text.isEmpty ? "request failed" : text
    }
}

/// React to pushes **without** re-reading — `ApiHooks.kt:67`'s
/// `OnStateEvents`, the `useStateEvents` analog.
///
/// One push on Home is consumed this way rather than as a nudge, and the
/// reason is in Android's own code: `satellites.wifi.changed` carries every
/// room's new link, and "every `/api/satellites` read opens an MPD connection
/// per room" while "every room sends one a minute"
/// (`HomeScreen.kt:151-153`). A six-room house would otherwise make six MPD
/// connections a minute for nothing. The payload's consumer is part 2's; this
/// is the subscription it needs.
///
/// It is a value and not a view modifier so the filtering is testable, which
/// is the whole reason `rememberApi` became a type here.
public struct StateEventFilter: Sendable {

    private let types: Set<String>
    private let onEvent: @Sendable (StateEvent) -> Void

    public init(_ types: Set<String>, onEvent: @Sendable @escaping (StateEvent) -> Void) {
        self.types = types
        self.onEvent = onEvent
    }

    public func received(_ event: StateEvent) {
        guard types.contains(event.type) else { return }
        onEvent(event)
    }
}
