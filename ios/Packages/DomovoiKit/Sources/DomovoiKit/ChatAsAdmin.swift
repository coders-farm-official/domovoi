import Foundation

/// The home server's chats as an admin (CH-08, 1.6.0). Android's
/// `ChatAsAdmin.kt`, a128ef06.
///
/// The server decides who sees which chat from who asks
/// (`domovoi/chat_access.py` `viewer_from_request`): this phone's device key,
/// and an admin session's Bearer. The dashboard sends its admin session with
/// every chat call, so an admin sees "My chats" / "All chats in the house"
/// and can read, share and delete another device's private chat. The phone
/// did not send its own admin session (Settings → Admin on this phone), so
/// the list never had the admin's view and the filter was never offered.
///
/// Now every home-server chat read and change goes with the admin session
/// while this phone holds one for the active server (``AdminSession/call(_:)``:
/// only to the server it was issued by, after it proves itself again), and as
/// the phone alone otherwise. A session the server has ended signs the phone
/// out (``AdminSession``); the shell's identity change then empties the lists
/// and they are read again as the phone (``ChatModel/identityChanged()``).
struct ChatCaller: Sendable {
    let client: DomovoiClient
    let admin: AdminSession

    /// One home-server chat call: as an admin while this phone holds an admin
    /// session for the active server, else as the phone. `onlyTo`: the server
    /// the call is meant for (a write a row drives); nil, the active one.
    ///
    /// The Bearer goes only to the server that issued it: an `onlyTo` that
    /// isn't that server sends nothing (``DomovoiClient/serverChanged``), as
    /// the client refuses any call held to a server that is no longer active.
    func raw(method: String, path: String, body: Data? = nil, onlyTo: String? = nil) async throws(DomovoiError) -> Data {
        let sentBody = body ?? ((method == "GET" || method == "DELETE") ? nil : DomovoiClient.emptyObject)
        if admin.signedIn {
            let client = client
            do {
                return try await admin.call { headers, server in
                    if let onlyTo, ServerCredentials.normalize(onlyTo) != ServerCredentials.normalize(server) {
                        throw DomovoiError.unreachable(DomovoiClient.serverChanged)
                    }
                    return try await client.raw(method: method, path: path, body: sentBody, headers: headers, onlyTo: server)
                }
            } catch is AdminSession.NotSignedIn {
                // No session after all (it lapsed, or the server changed):
                // as the phone.
            } catch let trouble as DomovoiError {
                throw trouble
            } catch {
                // The server couldn't prove the identity the session is bound
                // to: nothing was sent.
                throw DomovoiError.unreachable("\(error)")
            }
        }
        return try await client.raw(method: method, path: path, body: sentBody, onlyTo: onlyTo)
    }

    func get<T: Decodable>(_ path: String, as type: T.Type = T.self) async throws(DomovoiError) -> T {
        try DomovoiClient.decode(try await raw(method: "GET", path: path), as: type)
    }

    func patch<T: Decodable>(_ path: String, body: Data?, as type: T.Type = T.self) async throws(DomovoiError) -> T {
        try DomovoiClient.decode(try await raw(method: "PATCH", path: path, body: body), as: type)
    }

    func send(method: String, path: String, body: Data? = nil, onlyTo: String? = nil) async throws(DomovoiError) {
        _ = try await raw(method: method, path: path, body: body, onlyTo: onlyTo)
    }
}
