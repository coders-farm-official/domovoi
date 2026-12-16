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

    private let admits: @MainActor () -> Bool
    private let prove: @MainActor () async -> Void
    private let apply: @MainActor (Standing) -> Void
    private var epoch = 0

    /// - Parameters:
    ///   - admits: the synchronous question Android asks per request —
    ///     whether the proof is fresh for the **current** server and the
    ///     token may go.
    ///   - prove: takes a new proof (`prepareIdentity`), which `admits`
    ///     cannot take itself.
    ///   - apply: acts on the standing (installs or lifts the block).
    public init(
        admits: @escaping @MainActor () -> Bool,
        prove: @escaping @MainActor () async -> Void,
        apply: @escaping @MainActor (Standing) -> Void
    ) {
        self.admits = admits
        self.prove = prove
        self.apply = apply
    }

    /// The proof the page was handed its token under is gone: the network
    /// changed, or the server moved. Shut now, ask afterwards.
    public func proofGone() {
        epoch += 1
        set(.shut)
    }

    /// Take a fresh proof and re-ask. Open only when it is fresh for the
    /// current server; shut otherwise. A newer ``proofGone()`` while this was
    /// waiting on the house wins over it.
    public func reprove() async {
        epoch += 1
        let mine = epoch
        await prove()
        guard mine == epoch else { return }
        set(admits() ? .open : .shut)
    }

    private func set(_ next: Standing) {
        guard next != standing else { return }
        standing = next
        apply(next)
    }

    /// The gate for a real client: fresh means the active server is still
    /// `address` and ``DomovoiClient/tokenForDownload(_:)`` hands a token for
    /// `page`.
    public static func make(
        container: AppContainer,
        address: String,
        page: URL,
        apply: @escaping @MainActor (Standing) -> Void
    ) -> EditorEgressGate {
        EditorEgressGate(
            admits: {
                guard container.store.serverURL == address else { return false }
                let token = try? container.client.tokenForDownload(page)
                return !(token ?? "").isEmpty
            },
            prove: {
                await container.client.prepareIdentity(forAddress: address, wsUpgrade: false)
            },
            apply: apply
        )
    }
}
