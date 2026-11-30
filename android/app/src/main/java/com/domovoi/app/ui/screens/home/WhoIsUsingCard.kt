package com.domovoi.app.ui.screens.home

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.data.ServerCredentials
import com.domovoi.app.net.AskOutcome
import com.domovoi.app.net.ElsewhereOffer
import com.domovoi.app.net.HouseholdLock
import com.domovoi.app.net.LocalSharedScreen
import com.domovoi.app.net.WHO_NEW
import com.domovoi.app.net.WHO_NOT_NOW
import com.domovoi.app.net.WHO_SHARED
import com.domovoi.app.net.WHO_SUB
import com.domovoi.app.net.WHO_TITLE
import com.domovoi.app.net.decode
import com.domovoi.app.net.encodePathSegment
import com.domovoi.app.net.failureText
import com.domovoi.app.net.rememberApi
import com.domovoi.app.net.rememberDeviceAnswer
import com.domovoi.app.net.whoCardShown
import com.domovoi.app.ui.components.AvatarBubble
import com.domovoi.app.ui.components.DomovoiCard
import com.domovoi.app.ui.components.WhoCatArt
import com.domovoi.app.ui.screens.people.ClaimAskLine
import com.domovoi.app.ui.screens.people.ClaimOfferBlock
import com.domovoi.app.ui.screens.people.Person
import com.domovoi.app.ui.screens.people.claimHere
import com.domovoi.app.ui.screens.people.rememberAdminHere
import com.domovoi.app.ui.screens.people.startAsk
import com.domovoi.app.ui.screens.settings.dashboardSettingsUrl
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/**
 * Home's "Who's using this phone?" (claim approval, 1.5.0; the dashboard's
 * WhoIsUsingCard): on a paired phone that is nobody's, not a shared screen,
 * not a room, not hidden with "Not now" (7 days, kept on the phone). The
 * household's people as buttons: a person nobody has is this phone's at
 * once; one another device has gets the ask ("Ask Sam's devices").
 * "Someone new? Welcome!" asks to add them; "This is a shared screen" is an
 * admin's mark. After "This is not me" and its refresh, this is what Home
 * shows.
 */
@Composable
internal fun rememberWhoCardShown(): Boolean {
    val app = LocalApp.current
    val server by app.prefs.serverUrl.collectAsState()
    val token by app.prefs.deviceToken.collectAsState()
    val owners by app.prefs.deviceOwners.collectAsState()
    val snoozes by app.prefs.whoSnooze.collectAsState()
    val ask by app.claimAsk.state.collectAsState()
    val shared = LocalSharedScreen.current
    val here = ServerCredentials.normalize(server)
    val snoozed = remember(snoozes, here) { app.prefs.whoSnoozedAt(here) }
    return whoCardShown(
        paired = !token.isNullOrBlank(),
        owner = owners[here],
        shared = shared,
        roomMode = HouseholdLock.roomModeActive,
        snoozed = snoozed,
        ask = ask?.takeIf { it.server == here },
    )
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun WhoIsUsingCard() {
    val app = LocalApp.current
    val toast = LocalToast.current
    val context = LocalContext.current
    val server by app.prefs.serverUrl.collectAsState()
    val ask by app.claimAsk.state.collectAsState()
    val admin = rememberAdminHere()
    val people = rememberApi(server) { it.api.get("/api/people").decode<List<Person>>() }
    var busy by remember { mutableStateOf(false) }
    var offer by remember { mutableStateOf<ElsewhereOffer?>(null) }
    var adding by remember { mutableStateOf(false) }
    var newName by remember { mutableStateOf("") }
    var dup by remember { mutableStateOf<AskOutcome.PersonExists?>(null) }
    val here = ServerCredentials.normalize(server)
    val asking = com.domovoi.app.net.whoCardAsk(ask?.takeIf { it.server == here })

    fun pick(id: Long, name: String) {
        busy = true
        dup = null
        offer = null
        app.scope.launch {
            // Nobody's phone: a first claim, never warned (nothing to clear).
            val out = claimHere(app, id, false, name)
            busy = false
            when {
                out.ok -> toast(out.message)
                out.offer != null -> offer = out.offer
                else -> toast(out.message)
            }
        }
    }

    DomovoiCard(Modifier.fillMaxWidth()) {
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Row(verticalAlignment = Alignment.Bottom, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                WhoCatArt(tint = Domovoi.colors.fgMuted)
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(WHO_TITLE, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold, color = Domovoi.colors.fg)
                    Text(WHO_SUB, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
                }
            }
            if (asking != null) {
                ClaimAskLine(onlyUnfinishedYes = true)
                return@Column
            }
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                people.data.orEmpty().forEach { p ->
                    OutlinedButton(enabled = !busy, onClick = { pick(p.id, p.name) }) {
                        AvatarBubble(p.name, size = 20)
                        Text("  ${p.name}")
                    }
                }
                OutlinedButton(enabled = !busy, onClick = { adding = !adding; dup = null }) { Text(WHO_NEW) }
            }
            offer?.let { ClaimOfferBlock(it) { offer = null } }
            if (adding) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedTextField(
                        value = newName,
                        onValueChange = { newName = it.take(60) },
                        singleLine = true,
                        placeholder = { Text("your name") },
                        modifier = Modifier.weight(1f),
                    )
                    Button(enabled = !busy && newName.isNotBlank(), onClick = {
                        busy = true
                        dup = null
                        // The house's answer decides: an admin's yes to wait
                        // for, or (with "New people can add themselves" on)
                        // this phone theirs at once.
                        startAsk(app, toast, onPersonExists = { dup = it }) {
                            app.claimAsk.askNewPerson(here, newName).also {
                                busy = false
                                if (it is AskOutcome.Started) adding = false
                            }
                        }
                    }) { Text("add me") }
                }
            }
            dup?.let { d ->
                Text(d.detail, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fg)
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    d.people.forEach { (id, name) ->
                        Button(enabled = !busy, onClick = { pick(id, name) }) { Text("that’s me ($name)") }
                    }
                }
            }
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(enabled = !busy, onClick = {
                    if (!admin) {
                        // An admin marks it: on the dashboard, from here.
                        val url = dashboardSettingsUrl(server, "phones-and-browsers")
                        val opened = url != null && runCatching {
                            context.startActivity(android.content.Intent(android.content.Intent.ACTION_VIEW, android.net.Uri.parse(url)))
                        }.isSuccess
                        if (!opened) toast("an admin marks it on the dashboard: Settings → Phones & browsers")
                        return@OutlinedButton
                    }
                    busy = true
                    app.scope.launch {
                        try {
                            val deviceId = app.prefs.deviceIdFor(here)
                            val row = app.admin.act { h, srv ->
                                com.domovoi.app.net.requireSameServer(srv, here)
                                app.api.patch(
                                    "/api/devices/${encodePathSegment(deviceId)}/shared-screen",
                                    buildJsonObject { put("shared_screen", true) },
                                    headers = h, onlyTo = srv,
                                )
                            }
                            (row as? JsonObject)?.let { rememberDeviceAnswer(app.prefs, here, it) }
                            toast("this phone is a shared screen now")
                        } catch (e: Exception) {
                            toast(failureText("mark it", e))
                        } finally {
                            busy = false
                        }
                    }
                }) { Text(WHO_SHARED) }
                TextButton(onClick = { app.prefs.setWhoSnooze(here, System.currentTimeMillis()) }) {
                    Text(WHO_NOT_NOW, color = Domovoi.colors.fgMuted)
                }
            }
        }
    }
}
