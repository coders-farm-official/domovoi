import Foundation

/// Whether the document editor's page may send anything to the house right
/// now. R8M-PHONES-2.
///
/// ### The hole
///
/// The editor page is handed the household token once
/// (``DocumentsWebEditorRules/OneShotToken``) and then attaches it to every
/// `fetch` it makes. Android refuses each of those requests unless the
/// identity gate's proof is fresh for the active server
/// (`WebEditorHost.kt`, `shouldInterceptRequest` →
/// `tokenForDownload`). `WKWebView` has no per-request hook, so before this
/// type a phone that moved to another network kept a live page that went on
/// sending the token to whatever answered at the house's address there.
///
/// ### The rule
///
/// A request the page makes **without a fresh proof is refused, and the
/// token is not attached** because the request never leaves the web view:
/// the app installs a block-everything content rule (``Standing/shut``)
/// whenever the proof is gone, and lifts it only when
/// ``reprove()`` finds the proof fresh again for the current server. The
/// fail-closed move comes first: ``proofGone()`` is synchronous and shuts
/// at once, and only then does anything ask the house.
///
/// ### When the gate is shut (R8M-PHONES-2, second round)
///
/// Whenever the identity gate would refuse the token, **whatever ended the
/// proof**, because the page's timers go on sending it:
///
///  - the identity gate's own epoch (a network change, a replaced pin, a
///    return from the background): ``listen(to:)`` shuts at once, then
///    re-proves;
///  - the app leaving the foreground, at the point the identity gate marks it
///    (``IdentityGate/Event/leftForeground``): shut **before** the app can be
///    suspended, and reopened only under a fresh proof on return, so a timer
///    that fires on resume finds the block already installed;
///  - the proof's ten minutes (``ProofLease``): renewed at nine without a
///    shut; shut, then re-proved, only when the renewal fails.
///
/// `.unproven` and a server's wait are still not reasons to **end the
/// session** (``DocumentsWebEditorRules/sessionEnd(activeServerURL:pageServerURL:identityChanged:trouble:)``
/// says why: the page and its unsaved text stay). They are reasons to shut
/// this gate, which refuses requests and keeps the page — Android's exact
/// behaviour.
@MainActor
public final class EditorEgressGate {

    public enum Standing: Sendable, Equatable {
        /// The page's requests go through.
        case open
        /// Every request the page makes is refused.
        case shut
    }

    /// **Starts shut.** Nothing the page sends is admitted until
    /// ``reprove()`` has found a fresh proof for the current server, so the
    /// page is not loaded, and the block is not lifted, before then.
    public private(set) var standing: Standing = .shut

    /// The app is off the screen (or about to be suspended): shut, and not
    /// reopened until it is back.
    public private(set) var suspended = false

    /// ``stopListening()`` is final: a reprove queued before it must not
    /// reopen the page after it. ``listen(to:)`` lifts it.
    private var stopped = false

    private let admits: @MainActor () -> Bool
    private let prove: @MainActor () async -> Void
    private let apply: @MainActor (Standing) -> Void
    private let sleep: @Sendable (Duration) async throws -> Void
    private let retryAfter: Duration
    private var epoch = 0
    private var lease: ProofLease?
    private var retryTask: Task<Void, Never>?
    private var listening: (identity: IdentityGate, token: Int)?
    private let renewal: (@MainActor () async -> Bool)?
    private let leaseTimes: (renew: Duration, lapse: Duration)

    /// - Parameters:
    ///   - admits: the synchronous question Android asks per request —
    ///     whether the proof is fresh for the **current** server and the
    ///     token may go.
    ///   - prove: takes a **new** proof, which `admits` cannot take itself.
    ///   - apply: acts on the standing (installs or lifts the block).
    ///   - renew: a new proof taken while the gate is open, true when it
    ///     worked. Defaults to `prove` and then `admits`.
    ///   - sleep: how time passes, for the ten-minute lease and the retry.
    public init(
        admits: @escaping @MainActor () -> Bool,
        prove: @escaping @MainActor () async -> Void,
        apply: @escaping @MainActor (Standing) -> Void,
        renew: (@MainActor () async -> Bool)? = nil,
        sleep: @escaping @Sendable (Duration) async throws -> Void = { try await Task.sleep(for: $0) },
        renewAfter: Duration = ProofLease.renewAfter,
        lapseAfter: Duration = ProofLease.lapseAfter,
        retryAfter: Duration = .seconds(30)
    ) {
        self.admits = admits
        self.prove = prove
        self.apply = apply
        self.renewal = renew
        self.sleep = sleep
        self.retryAfter = retryAfter
        self.leaseTimes = (renewAfter, lapseAfter)
    }

    /// The proof the page was handed its token under is gone: the network
    /// changed, or the server moved. Shut now, ask afterwards.
    public func proofGone() {
        epoch += 1
        lease?.stop()
        retryTask?.cancel()
        retryTask = nil
        set(.shut)
    }

    /// Take a fresh proof and re-ask. Open only when it is fresh for the
    /// current server; shut otherwise. A newer ``proofGone()`` while this was
    /// waiting on the house wins over it. While the app is off the screen it
    /// does nothing: the gate stays shut until ``returned()``.
    public func reprove() async {
        guard !suspended, !stopped else { return }
        epoch += 1
        let mine = epoch
        retryTask?.cancel()
        retryTask = nil
        await prove()
        guard mine == epoch, !suspended, !stopped else { return }
        if admits() {
            set(.open)
            startLease()
        } else {
            lease?.stop()
            set(.shut)
            scheduleRetry()
        }
    }

    // ---- the identity gate's own endings ------------------------------------

    /// Follow `identity`: shut whenever it ends a proof, whatever the cause
    /// (``IdentityGate/Event``), and reopen only under a fresh one.
    public func listen(to identity: IdentityGate) {
        unhook()
        stopped = false
        let token = identity.onEvent { [weak self] event in
            // On the main thread (the shell's scene handler, which is where
            // the departure is marked) it is heard **right here**, so the
            // block is installed before that call returns; a hop would leave
            // the page open for one more turn of the main actor.
            if Thread.isMainThread {
                MainActor.assumeIsolated { self?.heard(event) }
            } else {
                Task { @MainActor in self?.heard(event) }
            }
        }
        listening = (identity, token)
    }

    /// Stop following the identity gate, and **shut**: a gate nobody is
    /// minding must not leave the page open.
    public func stopListening() {
        stopped = true
        unhook()
        proofGone()
    }

    private func unhook() {
        if let listening { listening.identity.removeEventSink(listening.token) }
        listening = nil
    }

    /// One of the identity gate's endings.
    public func heard(_ event: IdentityGate.Event) {
        switch event {
        case .epochChanged:
            proofGone()
            if !suspended { Task { await reprove() } }
        case .leftForeground:
            leftForeground()
        case .returnedToForeground:
            returned()
        }
    }

    /// The app is leaving the screen, and may be suspended: shut now, so the
    /// block is installed before the page's timers can run again.
    public func leftForeground() {
        suspended = true
        proofGone()
    }

    /// The app is back. Reopen only under a fresh proof.
    public func returned() {
        guard suspended else { return }
        suspended = false
        Task { await reprove() }
    }

    // ---- the proof's ten minutes --------------------------------------------

    private func startLease() {
        if lease == nil {
            lease = ProofLease(
                renewAfter: leaseTimes.renew,
                lapseAfter: leaseTimes.lapse,
                sleep: sleep,
                renew: { [weak self] in
                    guard let self else { return false }
                    if let renewal = self.renewal { return await renewal() }
                    await self.prove()
                    return self.admits()
                },
                lapsed: { [weak self] in self?.lapsed() }
            )
        }
        lease?.begin()
    }

    /// The renewal failed (or never finished) and the proof is gone: shut,
    /// then try to prove again.
    private func lapsed() {
        proofGone()
        if !suspended { Task { await reprove() } }
    }

    /// A refused proof is tried again, so a page left shut by a house that
    /// was not answering comes back without the person closing it.
    private func scheduleRetry() {
        guard !suspended else { return }
        let sleep = self.sleep
        let after = retryAfter
        retryTask = Task { [weak self] in
            do { try await sleep(after) } catch { return }
            guard let self, !Task.isCancelled else { return }
            await self.reprove()
        }
    }

    private func set(_ next: Standing) {
        guard next != standing else { return }
        standing = next
        apply(next)
    }

    /// The gate for a real client: fresh means the active server is still
    /// `address` and ``DomovoiClient/tokenForDownload(_:)`` hands a token for
    /// `page`. Every proof it takes is a **new** one, so its ten minutes
    /// count from here.
    public static func make(
        container: AppContainer,
        address: String,
        page: URL,
        apply: @escaping @MainActor (Standing) -> Void
    ) -> EditorEgressGate {
        // Opened only by a proof taken **just now**: a failed renewal must not
        // be answered by the old verdict, which may still have a minute left,
        // or the page would be given a fresh ten minutes on a proof that is
        // already running out.
        let took = ProofTaken()
        let admits: @MainActor () -> Bool = {
            guard took.fresh, container.store.serverURL == address else { return false }
            let token = try? container.client.tokenForDownload(page)
            return !(token ?? "").isEmpty
        }
        let gate = EditorEgressGate(
            admits: admits,
            prove: { took.fresh = await container.client.renewIdentity(forAddress: address) },
            apply: apply,
            renew: {
                took.fresh = await container.client.renewIdentity(forAddress: address)
                return admits()
            }
        )
        gate.listen(to: container.identity)
        return gate
    }
}

@MainActor
private final class ProofTaken {
    var fresh = false
}
