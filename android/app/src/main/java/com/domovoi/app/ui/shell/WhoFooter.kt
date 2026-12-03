package com.domovoi.app.ui.shell

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.data.ServerCredentials
import com.domovoi.app.net.HouseholdLock
import com.domovoi.app.net.LocalSharedScreen
import com.domovoi.app.net.WHO_FOOTER_ASK
import com.domovoi.app.net.WHO_FOOTER_SHARED
import com.domovoi.app.net.adminHere
import com.domovoi.app.net.whoFooter
import com.domovoi.app.ui.components.AvatarBubble
import com.domovoi.app.ui.theme.Domovoi

/**
 * Whose phone this is, with the admin state under it (1.5.1): the
 * dashboard's SidebarFooter (net/ClaimWaiting.kt [whoFooter] has the
 * rules). At the foot of the wide layout's sidebar, and at the top of
 * Settings on every width. "sign in" opens Admin on this phone; "who's
 * using this?" shows Home's card again (its "Not now" cleared).
 */
@Composable
internal fun ThisPhoneWho(navigate: (Route) -> Unit, modifier: Modifier = Modifier) {
    val app = LocalApp.current
    val server by app.prefs.serverUrl.collectAsState()
    val owners by app.prefs.deviceOwners.collectAsState()
    val token by app.prefs.deviceToken.collectAsState()
    val adminState by app.admin.state.collectAsState()
    val shared = LocalSharedScreen.current
    val openSettingsTab = LocalOpenSettingsTab.current
    if (server.isBlank()) return
    val here = ServerCredentials.normalize(server)
    val f = whoFooter(
        ownerName = owners[here]?.name,
        shared = shared,
        admin = adminHere(adminState, server),
        canAsk = !token.isNullOrBlank() && !HouseholdLock.roomModeActive,
    )
    Row(
        modifier,
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        AvatarBubble(if (f.title == WHO_FOOTER_SHARED) "Shared" else f.title, size = 30)
        Column(Modifier.weight(1f)) {
            Text(
                f.title,
                style = MaterialTheme.typography.bodyMedium,
                color = Domovoi.colors.fg,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            f.adminLine?.let { line ->
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(line, style = MaterialTheme.typography.labelMedium, color = Domovoi.colors.fgMuted)
                    if (f.offerSignIn) {
                        Text(" · ", style = MaterialTheme.typography.labelMedium, color = Domovoi.colors.fgMuted)
                        Text(
                            "sign in",
                            style = MaterialTheme.typography.labelMedium,
                            color = Domovoi.colors.brand,
                            modifier = Modifier
                                .heightIn(min = 32.dp)
                                .clickable(onClickLabel = "sign in as admin") { openSettingsTab("admin-on-phone") }
                                .padding(vertical = 6.dp),
                        )
                    }
                }
            }
            if (f.offerWhoIsUsing) {
                Text(
                    WHO_FOOTER_ASK,
                    style = MaterialTheme.typography.labelMedium,
                    color = Domovoi.colors.brand,
                    modifier = Modifier
                        .heightIn(min = 32.dp)
                        .clickable(onClickLabel = "show who's using this phone") {
                            app.prefs.setWhoSnooze(here, null)
                            navigate(Route.Home)
                        }
                        .padding(vertical = 6.dp),
                )
            }
        }
    }
}
