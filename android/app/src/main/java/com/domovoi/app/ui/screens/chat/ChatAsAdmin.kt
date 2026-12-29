package com.domovoi.app.ui.screens.chat

import com.domovoi.app.AppContainer
import com.domovoi.app.net.AdminSession
import com.domovoi.app.net.DomovoiJson
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody

/*
 * The home server's chats as an admin (CH-08, 1.6.0). The server decides
 * who sees which chat from who asks (domovoi/chat_access.py
 * viewer_from_request): this phone's device key, and an admin session's
 * Bearer. The dashboard sends its admin session with every chat call, so an
 * admin sees "My chats" / "All chats in the house" and can read, share and
 * delete another device's private chat. The phone did not send its own
 * admin session (Settings → Admin on this phone), so the list never had the
 * admin's view and the filter was never offered.
 *
 * Now every home-server chat read and change goes with the admin session
 * while this phone holds one for the active server (AdminSession.call: only
 * to the server it was issued by, after it proves itself again), and as the
 * phone alone otherwise. A session the server has ended signs the phone out
 * (AdminSession), and the list is read again as the phone.
 */

/** Whether the list asks for every chat in the house: only an admin may
 *  (the server answers 403 `admin_required` otherwise), so a filter left on
 *  "All chats" after signing out reads "My chats". */
internal fun chatListAll(adminSignedIn: Boolean, wantAll: Boolean): Boolean = adminSignedIn && wantAll

/** The admin's filter shows while this phone is signed in as an admin, as
 *  the dashboard shows it to a signed-in admin (chat.jsx `admin &&`). */
internal fun offersAdminScope(adminSignedIn: Boolean): Boolean = adminSignedIn

/** The admin session's Bearer goes only to the active house: a call meant for
 *  another server ([onlyTo], normalized) is made as the phone, never as the admin. */
internal fun adminTokenMayGo(adminHere: Boolean, onlyTo: String?, activeServer: String): Boolean =
    adminHere && (onlyTo == null ||
        com.domovoi.app.data.ServerCredentials.normalize(onlyTo) == com.domovoi.app.data.ServerCredentials.normalize(activeServer))

/**
 * One home-server chat call, as an admin while this phone holds an admin
 * session for the active server, else as the phone. [onlyTo]: the server
 * the call is meant for (ApiClient.raw); null: the active one.
 */
internal suspend fun chatCall(
    app: AppContainer,
    method: String,
    path: String,
    body: JsonElement? = null,
    onlyTo: String? = null,
): JsonElement {
    val payload = { body?.toString()?.toRequestBody(JSON) ?: if (method == "GET" || method == "DELETE") null else "{}".toRequestBody(JSON) }
    if (adminTokenMayGo(adminHere(app.admin.state.value, app.prefs.serverUrl.value), onlyTo, app.prefs.serverUrl.value)) {
        try {
            return parsed(app.admin.call { h, srv -> app.api.raw(method, path, payload(), headers = h, onlyTo = onlyTo ?: srv) })
        } catch (e: AdminSession.NotSignedIn) {
            // No session after all (it lapsed, or the server changed): as the phone.
        }
    }
    return parsed(app.api.raw(method, path, payload(), onlyTo = onlyTo))
}

private val JSON = "application/json".toMediaType()

private fun parsed(text: String): JsonElement =
    if (text.isBlank()) JsonNull else DomovoiJson.parseToJsonElement(text)
