package com.domovoi.app.ui.screens.home

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Wifi
import androidx.compose.material.icons.outlined.Print
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.decode
import com.domovoi.app.net.failureText
import com.domovoi.app.net.rememberApi
import com.domovoi.app.roommode.RoomDisplayModel
import com.domovoi.app.roommode.WifiQr
import com.domovoi.app.ui.components.DomovoiCard
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.buildJsonObject

/*
 * The guest Wi-Fi card on Home (1.6.0, web guest_wifi.jsx GuestWifiHomeCard):
 * the guest network's name, password and a code a phone camera joins from,
 * folded behind "Show the card". Typed chat's and voice's "show" on a phone
 * say it is here ("The guest Wi-Fi card is on the Home page, under Guest
 * Wi-Fi."). A household read (GET /api/guest-wifi takes the household token
 * in its header, which the app's client sends), so only a paired phone asks,
 * and never a shared screen: on the dashboard a screen an admin chose shows
 * it, which a phone isn't. An admin sets it on the dashboard (Settings →
 * Household → Guest Wi-Fi).
 */

/** The card (GET /api/guest-wifi `card`), only what the app shows. */
@Serializable
internal data class GuestWifiCardDoc(
    val ssid: String = "",
    val security_label: String? = null,
    /** Null for an open network. */
    val password: String? = null,
    /** The QR's rows, '#' dark, no quiet zone. */
    val qr: List<String>? = null,
    /** The saved password can't be read on the server (its key file is missing). */
    val broken: Boolean = false,
)

@Serializable
internal data class GuestWifiDoc(
    val configured: Boolean = false,
    val card: GuestWifiCardDoc? = null,
)

/** The dashboard's words for a card whose password the server can't open. */
internal const val GUEST_WIFI_BROKEN =
    "The saved password can't be read on this server (its key file is missing). An admin can type it again " +
        "in Settings → Household → Guest Wi-Fi."

internal const val GUEST_WIFI_SHOW = "Show the card"
internal const val GUEST_WIFI_HIDE = "Hide the card"

/** Whether Home asks for the card: a paired phone that isn't a shared screen. */
internal fun guestWifiAsked(paired: Boolean, shared: Boolean): Boolean = paired && !shared

/** The card to show, or null for none: not set up, or not read. */
internal fun guestWifiShown(doc: GuestWifiDoc?): GuestWifiCardDoc? =
    doc?.card?.takeIf { doc.configured && it.ssid.isNotBlank() }

/** The QR's rows when they can be drawn (rows of one length of '#' and '.'). */
internal fun guestWifiQr(card: GuestWifiCardDoc): List<String> {
    val rows = card.qr.orEmpty()
    if (rows.isEmpty() || rows.size > 177) return emptyList()
    val w = rows[0].length
    return if (w in 1..177 && rows.all { r -> r.length == w && r.all { it == '#' || it == '.' } }) rows else emptyList()
}

internal object GuestWifiApi {
    suspend fun read(api: ApiClient): GuestWifiDoc = api.get("/api/guest-wifi").decode()

    /** Whether the house has a printer that prints (a household read). */
    suspend fun hasPrinter(api: ApiClient): Boolean =
        api.get("/api/printers").decode<com.domovoi.app.ui.screens.printing.PrintersResponse>().hasPrinter

    suspend fun print(api: ApiClient) {
        api.post("/api/guest-wifi/print", buildJsonObject { })
    }
}

/** Home's read of the card ([guestWifiAsked] only); its data is null for none. */
@Composable
internal fun rememberGuestWifi(paired: Boolean, shared: Boolean) = guestWifiAsked(paired, shared).let { asked ->
    rememberApi(asked) { if (asked) runCatching { GuestWifiApi.read(it.api) }.getOrNull() else null }
}

/** The card, folded behind "Show the card". */
@Composable
internal fun HomeGuestWifiCard(card: GuestWifiCardDoc) {
    val app = LocalApp.current
    val toast = LocalToast.current
    val scope = rememberCoroutineScope()
    var open by rememberSaveable { mutableStateOf(false) }
    var printing by remember { mutableStateOf(false) }
    val printer = rememberApi(open, card.broken) {
        if (open && !card.broken) runCatching { GuestWifiApi.hasPrinter(it.api) }.getOrDefault(false) else false
    }
    DomovoiCard(Modifier.fillMaxWidth(), padding = 0) {
        Row(
            Modifier.fillMaxWidth().heightIn(min = 44.dp).padding(start = 16.dp, end = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Icon(Icons.Filled.Wifi, contentDescription = null, tint = Domovoi.colors.fgMuted, modifier = Modifier.size(16.dp))
            Text(RoomDisplayModel.WIFI_TITLE, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold,
                color = Domovoi.colors.fg, modifier = Modifier.weight(1f))
            Text(
                if (open) GUEST_WIFI_HIDE else GUEST_WIFI_SHOW,
                style = MaterialTheme.typography.labelLarge, color = Domovoi.colors.brandPress,
                modifier = Modifier.heightIn(min = 44.dp).clickable(role = Role.Button) { open = !open }.padding(horizontal = 8.dp, vertical = 12.dp),
            )
        }
        if (!open) return@DomovoiCard
        Column(Modifier.fillMaxWidth().padding(start = 16.dp, end = 16.dp, bottom = 16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            if (card.broken) {
                Text(GUEST_WIFI_BROKEN, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
                return@Column
            }
            val qr = guestWifiQr(card)
            if (qr.isNotEmpty()) WifiQr(qr, 180.dp)
            Column {
                Text("Network", style = MaterialTheme.typography.labelSmall, color = Domovoi.colors.fgMuted)
                Text(card.ssid, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.SemiBold, color = Domovoi.colors.fg)
            }
            Column {
                Text("Password", style = MaterialTheme.typography.labelSmall, color = Domovoi.colors.fgMuted)
                val pw = card.password
                if (pw != null) {
                    Text(pw, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.SemiBold,
                        fontFamily = FontFamily.Monospace, color = Domovoi.colors.fg)
                } else {
                    Text(RoomDisplayModel.WIFI_NO_PASSWORD, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg)
                }
            }
            if (qr.isNotEmpty()) {
                Text(RoomDisplayModel.WIFI_HOW, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
            }
            if (printer.data == true) {
                OutlinedButton(
                    enabled = !printing,
                    onClick = {
                        printing = true
                        scope.launch {
                            try {
                                GuestWifiApi.print(app.api)
                                toast("printing the guest Wi-Fi card")
                            } catch (e: CancellationException) {
                                throw e
                            } catch (e: Exception) {
                                toast(failureText("print", e))
                            } finally {
                                printing = false
                            }
                        }
                    },
                ) {
                    Icon(Icons.Outlined.Print, contentDescription = null, modifier = Modifier.size(16.dp))
                    androidx.compose.foundation.layout.Spacer(Modifier.size(6.dp))
                    Text(if (printing) "Sending…" else "Print the card")
                }
            }
        }
    }
}
