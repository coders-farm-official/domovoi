package com.domovoi.app.ui.screens.people

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.domovoi.app.AppContainer
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.data.ServerCredentials
import com.domovoi.app.net.AdminSession
import com.domovoi.app.net.ADMIN_WAITING_DETAIL
import com.domovoi.app.net.AnswerOutcome
import com.domovoi.app.net.ApiException
import com.domovoi.app.net.ApprovalRequest
import com.domovoi.app.net.AskKind
import com.domovoi.app.net.AskOutcome
import com.domovoi.app.net.AskStatus
import com.domovoi.app.net.ElsewhereOffer
import com.domovoi.app.net.KEY_REPLACE_DETAIL
import com.domovoi.app.net.KEY_REPLACE_TITLE
import com.domovoi.app.net.KeyPending
import com.domovoi.app.net.adminApprovalRequests
import com.domovoi.app.net.adminWaitingHintShown
import com.domovoi.app.net.adminWaitingText
import com.domovoi.app.net.answerBody
import com.domovoi.app.net.answerOutcome
import com.domovoi.app.net.approvalCardText
import com.domovoi.app.net.approvalDetail
import com.domovoi.app.net.approvalRequests
import com.domovoi.app.net.approverPerson
import com.domovoi.app.net.askCodeLine
import com.domovoi.app.net.askDevicesLabel
import com.domovoi.app.net.askLine
import com.domovoi.app.net.claimHeaders
import com.domovoi.app.net.concernsApprover
import com.domovoi.app.net.encodePathSegment
import com.domovoi.app.net.failureText
import com.domovoi.app.net.howLinked
import com.domovoi.app.net.keyPendingAskLabel
import com.domovoi.app.net.keyPendingDetail
import com.domovoi.app.net.keyPendingTitle
import com.domovoi.app.net.mergeApprovals
import com.domovoi.app.net.offerText
import com.domovoi.app.net.personDevices
import com.domovoi.app.net.rememberApi
import com.domovoi.app.net.rememberDeviceAnswer
import com.domovoi.app.net.visibleApprovals
import com.domovoi.app.ui.components.SectionLabel
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/*
 * Claim approval on the phone (1.5.0; net/ClaimApproval.kt for the rules,
 * web/static/claim_approval.jsx for the words): the offer after "this is me"
 * was refused because another device has the person, this phone's own
 * waiting line, the approval cards on the person's devices, the device-key
 * note's ask, and People → the person → devices.
 */

// ─── The asker ───────────────────────────────────────────────────────────

/** Whether this phone has an admin sign-in for the active server now (a
 *  live session, or one kept today): only then is "as admin" offered. */
@Composable
internal fun rememberAdminHere(): Boolean {
    val app = LocalApp.current
    val state by app.admin.state.collectAsState()
    val server by app.prefs.serverUrl.collectAsState()
    val here = ServerCredentials.normalize(server)
    return when (val s = state) {
        is AdminSession.State.SignedIn -> ServerCredentials.normalize(s.server) == here
        is AdminSession.State.Kept -> ServerCredentials.normalize(s.server) == here
        AdminSession.State.SignedOut -> false
    }
}

/** Start an ask in the app's scope (it outlives this screen) and say how
 *  it went in the toast when it was refused. */
internal fun startAsk(app: AppContainer, toast: (String) -> Unit, onPersonExists: (AskOutcome.PersonExists) -> Unit = {}, ask: suspend () -> AskOutcome) {
    app.scope.launch {
        when (val out = runCatching { ask() }.getOrElse { AskOutcome.Refused(0, null, failureText("ask", it)) }) {
            is AskOutcome.Started -> {}
            is AskOutcome.PersonExists -> onPersonExists(out)
            is AskOutcome.Refused -> toast(out.detail)
        }
    }
}

/**
 * "This is me" (or "not me", [personId] null) as an admin: the claim route
 * with this phone's admin session (the admin bypass), after any refusal an
 * admin gets past ([com.domovoi.app.net.claimAdminFixes]). Offered where
 * the phone has an admin sign-in, or can get one ("Sign in as admin").
 */
internal suspend fun adminClaimHere(app: AppContainer, personId: Long?, deleteChats: Boolean): ClaimOutcome {
    val server = ServerCredentials.normalize(app.prefs.serverUrl.value)
    val before = app.prefs.deviceOwnerFor(server)
    app.ownerFrames.claimStarted()
    var ok = false
    try {
        val change: suspend () -> ClaimOutcome = {
            try {
                val deviceId = app.prefs.deviceIdFor(server)
                val answer = app.admin.act { h, srv ->
                    com.domovoi.app.net.requireSameServer(srv, server)
                    app.api.put(
                        "/api/devices/${encodePathSegment(deviceId)}/person",
                        buildJsonObject { if (personId == null) put("person_id", JsonNull) else put("person_id", personId) },
                        headers = claimHeaders(deviceId, app.prefs.claimKeyFor(srv)) + h,
                        onlyTo = srv,
                    )
                }
                (answer as? JsonObject)?.let { rememberDeviceAnswer(app.prefs, server, it) }
                if (deleteChats) app.deletePhoneChats()
                val owner = app.prefs.deviceOwnerFor(server)
                ok = true
                ClaimOutcome(true, if (owner == null) "this phone isn’t anyone’s now" else "this phone is ${owner.name}’s now")
            } catch (e: ApiException) {
                ClaimOutcome(false, com.domovoi.app.net.refusalDetail(e.body) ?: failureText("claim", e))
            } catch (e: Exception) {
                ClaimOutcome(false, failureText("claim", e))
            }
        }
        return if (before != null && before.id != personId) app.refreshForPerson(before.name) { change() } else change()
    } finally {
        app.claimEnded(refused = !ok)
    }
}

/**
 * After "this is me" was refused because another phone or browser has the
 * person: the house's sentence as it is, "Ask <Name>'s devices" when they
 * can say yes, and the admin route only where this phone has an admin
 * sign-in. [deleteChats]: the on-phone chats answer given before the claim
 * (applied when the change lands).
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun ClaimOfferBlock(offer: ElsewhereOffer, deleteChats: Boolean = false, onDone: () -> Unit) {
    val app = LocalApp.current
    val toast = LocalToast.current
    val admin = rememberAdminHere()
    var busy by remember(offer) { mutableStateOf(false) }
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(offerText(offer), style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fg)
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (offer.available) {
                Button(enabled = !busy, onClick = {
                    busy = true
                    val server = ServerCredentials.normalize(app.prefs.serverUrl.value)
                    startAsk(app, toast) {
                        app.claimAsk.askClaim(server, offer.personId, offer.personName, deleteChats).also {
                            busy = false
                            if (it is AskOutcome.Started) onDone()
                        }
                    }
                }) { Text(askDevicesLabel(offer.personName)) }
            }
            // Signed in as admin here: at once. Not yet, where the phone can
            // sign in: "Sign in as admin", then the same (core-0204).
            com.domovoi.app.ui.screens.settings.SignInAsAdminButton(
                enabled = !busy,
                label = if (admin) "make it ${offer.personName}’s as admin" else com.domovoi.app.ui.screens.settings.SIGN_IN_AS_ADMIN,
            ) {
                busy = true
                app.scope.launch {
                    val out = adminClaimHere(app, offer.personId, deleteChats)
                    busy = false
                    toast(out.message)
                    if (out.ok) onDone()
                }
            }
        }
    }
}

/**
 * This phone's own request: the waiting line with its match code and
 * Cancel, then how it went with "ok". [kinds]: which asks this place shows
 * (the device-key one has its own note).
 */
@Composable
internal fun ClaimAskLine(kinds: Set<AskKind> = setOf(AskKind.Claim, AskKind.NewPerson), onlyUnfinishedYes: Boolean = false) {
    val app = LocalApp.current
    val s by app.claimAsk.state.collectAsState()
    val server by app.prefs.serverUrl.collectAsState()
    val ask = s?.takeIf { it.kind in kinds && it.server == ServerCredentials.normalize(server) }
        // The Who's-using card: never an approved ask's line (whoCardAsk).
        ?.let { if (onlyUnfinishedYes) com.domovoi.app.net.whoCardAsk(it) else it } ?: return
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(
                askLine(ask),
                style = MaterialTheme.typography.bodyMedium,
                color = if (ask.status == AskStatus.Denied || ask.status == AskStatus.Expired || ask.status == AskStatus.Closed) Domovoi.colors.err else Domovoi.colors.fg,
            )
            askCodeLine(ask)?.let {
                Text(it, style = MaterialTheme.typography.labelMedium, color = Domovoi.colors.fgMuted)
            }
        }
        if (ask.status == AskStatus.Pending) {
            TextButton(onClick = { app.scope.launch { app.claimAsk.cancel() } }) { Text("Cancel", color = Domovoi.colors.fgMuted) }
        } else {
            TextButton(onClick = { app.claimAsk.clear() }) { Text("ok", color = Domovoi.colors.brand) }
        }
    }
}

// ─── The device key that needs a yes ─────────────────────────────────────

/**
 * The registration's `device_key_pending` at the active server: what it
 * means, and the ask ("Ask Sam's devices", or an admin where nobody else
 * can say yes). While the ask waits, its line instead. Never starts over.
 */
@Composable
internal fun KeyPendingNotice(pending: KeyPending) {
    val app = LocalApp.current
    val toast = LocalToast.current
    val ask by app.claimAsk.state.collectAsState()
    val mine = ask?.takeIf { it.kind == AskKind.DeviceKey }
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        if (mine != null) {
            ClaimAskLine(setOf(AskKind.DeviceKey))
            return@Column
        }
        Text(keyPendingTitle(pending), style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.err)
        Text(keyPendingDetail(pending), style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
        var busy by remember(pending) { mutableStateOf(false) }
        OutlinedButton(enabled = !busy, onClick = {
            busy = true
            val server = ServerCredentials.normalize(app.prefs.serverUrl.value)
            startAsk(app, toast) {
                app.claimAsk.askDeviceKey(server, if (pending.byApproval) pending.personName else "").also { busy = false }
            }
        }) { Text(keyPendingAskLabel(pending)) }
    }
}

// ─── The approver ────────────────────────────────────────────────────────

/**
 * The approval cards, on any screen (the shell draws this over the
 * workspace): for the person this phone holds, proven by its device key
 * (never a shared screen), read with `GET /api/people/{id}/claim-requests`
 * at start and on every `claim_request` frame for that person; "Yes" /
 * "No", and a key replacement's code typed. Also "someone asked to
 * replace this phone's key", where this phone holds it.
 *
 * 1.5.1: signed in as admin here, every waiting request too
 * (`GET /api/admin/claim-requests`, answered with the admin session), and,
 * when not, "Someone is waiting for an admin to say yes" with "sign in"
 * while some wait (alerts/ClaimWaitingAlerts.kt; no name, code or device).
 */
@Composable
fun ClaimApprovalHost(modifier: Modifier = Modifier) {
    val app = LocalApp.current
    val toast = LocalToast.current
    val server by app.prefs.serverUrl.collectAsState()
    val owners by app.prefs.deviceOwners.collectAsState()
    val keysChanged by app.prefs.deviceKeysChanged.collectAsState()
    val sharedAnswers by app.prefs.sharedScreens.collectAsState()
    val shared = ServerCredentials.sharedAnswerFor(sharedAnswers, server) == true
    val owner = owners[ServerCredentials.normalize(server)]
    val caps = com.domovoi.app.net.LocalCapabilities.current
    val holdsKey = remember(server, keysChanged) { app.prefs.holdsDeviceKey(server) }
    val person = approverPerson(owner, holdsKey, shared)
    var reads by remember { mutableStateOf(0) }
    val requests = rememberApi(person?.id, reads) { a ->
        val pid = person?.id ?: return@rememberApi emptyList<ApprovalRequest>()
        approvalRequests(
            a.api.raw("GET", "/api/people/$pid/claim-requests", headers = mapOf(com.domovoi.app.net.DEVICE_ID_HEADER to a.prefs.deviceId))
                .let { if (it.isBlank()) null else com.domovoi.app.net.DomovoiJson.parseToJsonElement(it) },
        )
    }
    LaunchedEffect(person?.id, server) {
        app.claimRequestEvents.collect { ev -> if (concernsApprover(ev, person?.id, server, app.prefs.serverUrl.value)) reads++ }
    }
    var gone by remember(person?.id) { mutableStateOf(setOf<String>()) }
    var busy by remember { mutableStateOf<String?>(null) }
    var typing by remember { mutableStateOf<ApprovalRequest?>(null) }
    val replaceAsks by app.keyReplaceAsks.collectAsState()

    // A live admin Bearer (not a day kept for later): the only yes a key
    // still in use takes (`admin_only`).
    val adminState by app.admin.state.collectAsState()
    val liveAdmin = (adminState as? AdminSession.State.SignedIn)?.server
        ?.let { ServerCredentials.normalize(it) == ServerCredentials.normalize(server) } == true

    // Every waiting request, for a phone signed in as admin here (1.5.1:
    // where the "someone is waiting" notification leads), re-read on every
    // `claim_request` frame for anyone.
    var adminReads by remember { mutableStateOf(0) }
    val adminRequests = rememberApi(liveAdmin && !shared, adminReads, server) { a ->
        if (!liveAdmin || shared) return@rememberApi emptyList<ApprovalRequest>()
        try {
            a.admin.call { h, srv ->
                adminApprovalRequests(
                    a.api.raw("GET", "/api/admin/claim-requests", headers = h, onlyTo = srv)
                        .let { if (it.isBlank()) null else com.domovoi.app.net.DomovoiJson.parseToJsonElement(it) },
                )
            }
        } catch (e: kotlinx.coroutines.CancellationException) {
            throw e
        } catch (_: Exception) {
            // The sign-in lapsed, or the house is out of reach: no admin cards.
            emptyList()
        }
    }
    LaunchedEffect(liveAdmin, server) {
        if (liveAdmin) {
            app.claimRequestEvents.collect { ev ->
                if (com.domovoi.app.net.sameServer(server, app.prefs.serverUrl.value)) adminReads++
            }
        }
    }
    // Not signed in as admin: how many wait for one, never who.
    val waitingState by app.claimWaiting.state.collectAsState()
    val dismissedAt by app.prefs.claimDismissed.collectAsState()
    val waiting = waitingState?.takeIf { it.server == ServerCredentials.normalize(server) }?.waiting
    val hint = adminWaitingHintShown(waiting, liveAdmin, shared, dismissedAt[ServerCredentials.normalize(server)])

    fun answer(q: ApprovalRequest, yes: Boolean, code: String? = null) {
        busy = q.id
        app.scope.launch {
            val idHeader = mapOf(com.domovoi.app.net.DEVICE_ID_HEADER to app.prefs.deviceId)
            val out = try {
                if (yes && com.domovoi.app.net.answerNeedsAdmin(q)) {
                    app.admin.call { h, srv ->
                        app.api.post("/api/claim-requests/${q.id}/answer", answerBody(true, code), headers = idHeader + h, onlyTo = srv)
                    }
                } else if (q.viaAdmin) {
                    // From the admin list: the admin answers, yes or no.
                    app.admin.call { h, srv ->
                        app.api.post("/api/claim-requests/${q.id}/answer", answerBody(yes, code), headers = idHeader + h, onlyTo = srv)
                    }
                } else {
                    app.api.post("/api/claim-requests/${q.id}/answer", answerBody(yes, code), headers = idHeader, onlyTo = server)
                }
                AnswerOutcome.Done
            } catch (e: AdminSession.NotSignedIn) {
                AnswerOutcome.Refused("Only an admin (signed in) can say yes to this one.")
            } catch (e: ApiException) {
                answerOutcome(e)
            } catch (e: Exception) {
                AnswerOutcome.Refused(failureText("answer", e))
            }
            busy = null
            when (out) {
                AnswerOutcome.Done -> gone = gone + q.id
                is AnswerOutcome.Closed -> { gone = gone + q.id; toast(out.text) }
                is AnswerOutcome.WrongCode -> toast(out.text)
                is AnswerOutcome.Refused -> toast(out.text)
            }
            reads++
            adminReads++
            app.claimWaiting.refresh()
        }
    }

    val mine = if (person == null) emptyList() else requests.data.orEmpty()
    val cards = visibleApprovals(
        mergeApprovals(mine, if (liveAdmin && !shared) adminRequests.data.orEmpty() else emptyList()),
        app.prefs.deviceId, gone, System.currentTimeMillis(),
    )
    if (cards.isEmpty() && replaceAsks.isEmpty() && !hint) return
    Column(modifier.widthIn(max = 520.dp).fillMaxWidth().padding(horizontal = 12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        cards.forEach { q ->
            NoticeCard(
                text = approvalCardText(q, q.personName.ifBlank { person?.name.orEmpty() }),
                detail = approvalDetail(
                    q, liveAdmin,
                    showsChats = com.domovoi.app.net.approvalShowsChats(q, caps.chatsFollowPerson, owner),
                    adminChats = com.domovoi.app.net.approvalAdminChats(q, caps.chatsFollowPerson, owner, liveAdmin),
                ),
            ) {
                if (com.domovoi.app.net.approvalYesShown(q, liveAdmin)) {
                    Button(enabled = busy != q.id, onClick = { if (com.domovoi.app.net.answerNeedsTypedCode(q)) typing = q else answer(q, true) }) { Text("Yes") }
                } else {
                    // Only an admin's yes: sign in here, then say it (core-0204).
                    // Nothing on a phone that can't sign in as admin.
                    com.domovoi.app.ui.screens.settings.SignInAsAdminButton(enabled = busy != q.id) {
                        if (com.domovoi.app.net.answerNeedsTypedCode(q)) typing = q else answer(q, true)
                    }
                }
                OutlinedButton(enabled = busy != q.id, onClick = { answer(q, false) }) { Text("No") }
            }
        }
        if (hint && waiting != null) {
            NoticeCard(text = adminWaitingText(waiting.count), detail = ADMIN_WAITING_DETAIL) {
                Button(onClick = { app.pendingRoute.value = com.domovoi.app.alerts.CLAIM_APPROVALS_ROUTE }) { Text("sign in") }
                TextButton(onClick = { app.claimWaiting.engine.dismissHint() }) {
                    Text("dismiss", color = Domovoi.colors.fgMuted)
                }
            }
        }
        replaceAsks.forEach { rid ->
            NoticeCard(text = KEY_REPLACE_TITLE, detail = KEY_REPLACE_DETAIL) {
                OutlinedButton(onClick = {
                    app.scope.launch {
                        val failure = runCatching {
                            app.api.post(
                                "/api/claim-requests/$rid/answer", answerBody(false),
                                headers = mapOf(com.domovoi.app.net.DEVICE_ID_HEADER to app.prefs.deviceId), onlyTo = server,
                            )
                        }.exceptionOrNull()
                        // Sent, or already over (409): the card goes. Else it
                        // stays, and says so (the iPhone's words).
                        if (com.domovoi.app.net.keepMineCardGoes(failure)) {
                            app.keyReplaceAsks.value = app.keyReplaceAsks.value - rid
                        } else {
                            toast(com.domovoi.app.net.KEEP_MINE_FAILED)
                        }
                    }
                }) { Text("No, keep mine") }
                TextButton(onClick = { app.keyReplaceAsks.value = app.keyReplaceAsks.value - rid }) {
                    Text("dismiss", color = Domovoi.colors.fgMuted)
                }
            }
        }
    }
    typing?.let { q ->
        var code by remember(q.id) { mutableStateOf("") }
        AlertDialog(
            onDismissRequest = { typing = null },
            containerColor = Domovoi.colors.raised,
            title = { Text("Type the code", style = MaterialTheme.typography.titleMedium) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Type the 4-digit code ${q.askerName} shows", style = MaterialTheme.typography.bodyMedium)
                    OutlinedTextField(
                        value = code,
                        onValueChange = { v -> code = v.filter(Char::isDigit).take(4) },
                        singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.NumberPassword),
                    )
                }
            },
            confirmButton = {
                Button(enabled = code.length == 4, onClick = { typing = null; answer(q, true, code) }) { Text("Say yes") }
            },
            dismissButton = { TextButton(onClick = { typing = null }) { Text("cancel", color = Domovoi.colors.fgMuted) } },
        )
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun NoticeCard(text: String, detail: String?, actions: @Composable () -> Unit) {
    Surface(
        shape = androidx.compose.foundation.shape.RoundedCornerShape(12.dp),
        color = Domovoi.colors.raised,
        shadowElevation = 6.dp,
        border = androidx.compose.foundation.BorderStroke(1.dp, Domovoi.colors.border),
    ) {
        Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(text, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg)
            detail?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted) }
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) { actions() }
        }
    }
}

// ─── People → the person → devices ───────────────────────────────────────

/**
 * The person's phones and browsers and how each came to be theirs, for
 * the person's own proven devices (and admins): nothing at all for anyone
 * else (the house answers 403 and the section stays out).
 */
@Composable
internal fun PersonDevicesSection(person: Person) {
    val devices = rememberApi(person.id, eventTypes = setOf(com.domovoi.app.net.DEVICE_OWNER_CHANGED_EVENT)) { a ->
        personDevices(
            a.api.raw("GET", "/api/people/${person.id}/devices", headers = mapOf(com.domovoi.app.net.DEVICE_ID_HEADER to a.prefs.deviceId))
                .let { if (it.isBlank()) null else com.domovoi.app.net.DomovoiJson.parseToJsonElement(it) },
        )
    }
    val rows = devices.data ?: return
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        SectionLabel("devices")
        if (rows.isEmpty()) {
            Text("No phone or browser is ${person.name}’s.", style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
        }
        rows.forEach { d ->
            Column(verticalArrangement = Arrangement.spacedBy(1.dp)) {
                Text(
                    buildString {
                        append(d.name.ifBlank { d.deviceId })
                        if (d.kind.isNotBlank()) append(" · ").append(d.kind)
                        if (d.thisDevice) append(" · this one")
                    },
                    style = MaterialTheme.typography.bodyMedium,
                    color = Domovoi.colors.fg,
                )
                Text(
                    listOfNotNull(howLinked(d, ::claimDate), d.lastSeenAt?.let { "last seen ${claimDate(it)}" }).joinToString(" · "),
                    style = MaterialTheme.typography.labelSmall,
                    color = Domovoi.colors.fgMuted,
                )
            }
        }
    }
}

/** "30 Nov 2026" in the phone's own locale, or the text as it came. */
internal fun claimDate(iso: String?): String {
    if (iso.isNullOrBlank()) return ""
    val ms = com.domovoi.app.net.parseIsoMs(iso) ?: return iso
    return java.text.DateFormat.getDateInstance(java.text.DateFormat.MEDIUM).format(java.util.Date(ms))
}
