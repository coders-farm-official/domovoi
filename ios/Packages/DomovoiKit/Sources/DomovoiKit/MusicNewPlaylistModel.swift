import Foundation
import Observation

/// "new playlist" on Music's Playlists tab (core-0218, owner request
/// 2026-12-04): a blank playlist made from the tab itself, as the dashboard's
/// PlaylistsTab makes one (`music.jsx` `PlaylistForm` and `onCreatePlaylist`).
///
/// The web form's fields, in one request to the same create route the
/// add-to-playlist sheet uses (`POST /api/playlists`,
/// ``MusicPlaylistPath/create``): a trimmed name, and a description and an
/// emoji, each sent as `null` when left empty (the web's `playlistFields`).
/// The web's cover colour is left out, as on Android (095807c2c): the app's
/// playlist edit form has no colour either. It makes an **empty** playlist,
/// and the tab then opens it.
///
/// Who may: anyone the server lets make one. The route is the device tier
/// (`playlists.py`), the web's button is on the tab for everyone who sees the
/// tab, and so is this one; the server's refusal is shown if it gives one.
///
/// What goes wrong is said, never swallowed: a name already taken (409, the
/// unique index on lower-cased names) in plain words; no answer from the
/// house as "Creating the playlist failed (offline?)"; any other refusal in
/// the house's own sentence (``failureText(_:_:)``, Android's words). The
/// form stays open with the typing in it, as the web's does.
@MainActor
@Observable
public final class MusicNewPlaylistModel {

    /// The longest name and description the server takes (`schemas.py`
    /// `PlaylistCreate`).
    nonisolated public static let nameMax = 120
    nonisolated public static let descriptionMax = 500

    // MARK: - the form

    public var name = ""
    public var description = ""
    public var emoji = ""

    /// Whether the form is open.
    public private(set) var open = false
    public private(set) var busy = false
    /// Why the last create didn't happen, in words; nil when nothing went wrong.
    public private(set) var error: String?

    private let client: DomovoiClient
    private let container: AppContainer

    public init(container: AppContainer) {
        client = container.client
        self.container = container
    }

    /// `create` is offered: a name typed and nothing in flight.
    public var mayCreate: Bool {
        !busy && !name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    /// The form's preview of the badge: what the playlist will look like.
    public var preview: Playlist {
        Playlist(
            name: name,
            coverEmoji: MusicMoreStrings.clampEmoji(emoji).isEmpty ? nil : MusicMoreStrings.clampEmoji(emoji)
        )
    }

    /// The button: open the form, or close it (and forget the typing).
    public func toggle() {
        if open { cancel() } else { open = true; error = nil }
    }

    public func cancel() {
        open = false
        clear()
    }

    /// Another house: nothing typed here is for it.
    public func serverChanged() { cancel() }

    private func clear() {
        name = ""
        description = ""
        emoji = ""
        error = nil
    }

    // MARK: - the one request

    /// Make the playlist. The new playlist, or nil with ``error`` set.
    ///
    /// The id comes out of the 201's body: nothing else names it, and zero
    /// (``Playlist``'s default for a missing id) is Favorites, so an answer
    /// without one is reported rather than opened.
    public func create() async -> Playlist? {
        guard !busy else { return nil }
        let wanted = String(name.trimmingCharacters(in: .whitespacesAndNewlines).prefix(Self.nameMax))
        guard !wanted.isEmpty else {
            error = MusicMoreStrings.playlistNeedsName
            return nil
        }
        busy = true
        error = nil
        defer { busy = false }
        let body = Self.body(name: wanted, description: description, emoji: emoji)
        // The house this create is for, before the await: an answer landing
        // after a move of house names a playlist of the house left
        // (R8-IOS-REST-2, [[read-after-await-wrong-key]]), so it is dropped.
        let server = container.store.serverURL
        do throws(DomovoiError) {
            let answer = try await client.raw(
                method: "POST", path: MusicPlaylistPath.create, body: body, onlyTo: server
            )
            let made = try DomovoiClient.decode(answer, as: Playlist.self)
            guard container.store.serverURL == server else { return nil }
            guard made.id != MusicPlaylistPath.favoritesID else {
                error = MusicMoreStrings.createFailed(MusicMoreStrings.createGaveNoID)
                return nil
            }
            open = false
            clear()
            return made
        } catch let trouble {
            guard container.store.serverURL == server else { return nil }
            error = Self.failure(trouble, name: wanted)
            return nil
        }
    }

    /// The web's `playlistFields`: the name trimmed, and each optional field
    /// trimmed and sent as `null` when empty.
    nonisolated static func body(name: String, description: String, emoji: String) -> Data {
        func opt(_ s: String?) -> Any {
            let t = (s ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            return t.isEmpty ? NSNull() : t
        }
        let note = String(description.trimmingCharacters(in: .whitespacesAndNewlines).prefix(descriptionMax))
        let fields: [String: Any] = [
            "name": name,
            "description": opt(note),
            "cover_emoji": opt(MusicMoreStrings.clampEmoji(emoji)),
        ]
        // Strings or nulls: always encodable.
        return (try? JSONSerialization.data(withJSONObject: fields, options: [.sortedKeys])) ?? Data("{}".utf8)
    }

    /// A failed create in words (Android's `createPlaylistErrorText`): a
    /// taken name plainly, and anything else as every failure is said, the
    /// house's own sentence or "Creating the playlist failed (offline?)".
    nonisolated static func failure(_ trouble: DomovoiError, name: String) -> String {
        if trouble.failure?.status == 409 { return MusicMoreStrings.playlistNameTaken(name) }
        return failureText(MusicMoreStrings.creatingPlaylist, trouble)
    }
}
