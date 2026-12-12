package com.domovoi.app.ui.screens.settings

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalToast
import com.domovoi.app.assistant.AssistantSupport
import com.domovoi.app.ui.components.openWebLink
import com.domovoi.app.ui.components.webLinkOrNull
import com.domovoi.app.ui.theme.Domovoi

/**
 * The privacy policy's web address, linked from Settings → About & updates (Google
 * Play wants it in the app as well as on the store listing).
 *
 * docs/PRIVACY_POLICY.md as GitHub shows it on main: live once that file is
 * pushed to main, which has to happen before the store listing is submitted
 * (android/play/PUBLISH-CHECKLIST.md).
 * The owner may replace it with a Coders Farm page; blank shows no link
 * (owner rule: no control that cannot do what it says). Must be https.
 */
internal const val PRIVACY_POLICY_URL: String = "https://github.com/coders-farm-official/domovoi/blob/main/docs/PRIVACY_POLICY.md"

/** The policy link to show, or null while [url] is not a published https page. */
internal fun privacyPolicyLink(url: String = PRIVACY_POLICY_URL): String? =
    webLinkOrNull(url)?.takeIf { it.startsWith("https://", ignoreCase = true) }

/**
 * What the app keeps and where it goes, in a few sentences that hold for
 * every install. Each is backed by the app itself: the backup rules
 * (AlertsManifestTest), the phone chats' no-network test (NoNetworkTest:
 * only the model download and the lookup clients touch the network, and a
 * lookup runs only after its allow card, PhoneLookupsTest), the hand-offs
 * to the home server that only a tap starts ("ask the home server", "use
 * home server", "a letter for the home server", "send to home"), the
 * dependency list (OpenSourceLicencesTest: no analytics, advertising or
 * crash-reporting library), phone backup's screen and engine (BackupWords,
 * BackupEngineTest: home only, one way). docs/PRIVACY_POLICY.md says the same.
 */
internal fun privacyPoints(assistant: Boolean): List<String> = listOfNotNull(
    "What the app keeps stays in its private storage on this phone, outside cloud backups and phone-to-phone " +
        "transfers, and goes when the app is uninstalled.",
    if (assistant) {
        "Domovoi on this phone answers phone chats on this phone, and what you ask stays here. It goes online only " +
            "to download its model when you start that, and for a lookup you allow: a card shows the exact words " +
            "and where they would go first."
    } else {
        null
    },
    if (assistant) {
        "A document, a photo of a letter or a draft goes to your home server only when you choose to send it " +
            "there, and the photo of a letter is kept nowhere."
    } else {
        null
    },
    (if (assistant) {
        "Phone chats open the microphone only after you tap it, and never keep the audio: a spoken question is " +
            "kept as its words. "
    } else {
        ""
    }) + "Room mode, which you turn on yourself, listens for its wake word all the time and says what it sends " +
        "before it starts.",
    (if (assistant) "Phone chats, reply reports and problem reports stay" else "Problem reports stay") +
        " on this phone until you delete them; the app sends none of them anywhere unless you share one yourself.",
    PRIVACY_CALENDAR_POINT,
    PRIVACY_BACKUP_POINT,
    "There is no analytics, advertising or crash-reporting service in the app.",
)

/** Settings → Phone calendars (1.3.0), off until turned on. */
internal const val PRIVACY_CALENDAR_POINT =
    "If you turn on Phone calendars, the calendars you tick are copied to your Domovoi server, and nowhere " +
        "else: their events' titles, times and places (private events as \"busy\" only), never descriptions or " +
        "guests. Everyone in your household can see them, and Domovoi can read them out in any room. Turning " +
        "it off, or forgetting the server, deletes that copy."

/** Phone backup (1.6.0, backup/), off until set up: what it copies, that
 *  the whole household sees it, and that the phone never deletes from the
 *  house (BackupWords says the same on the backup screen). */
internal const val PRIVACY_BACKUP_POINT =
    "If you turn on Phone backup, the folders you choose (photos, videos and other files) are copied to your " +
        "Domovoi server, and nowhere else, only on your home Wi-Fi. HEIC photos also get a JPEG copy, a photo " +
        "you edit goes as an \"-edited\" copy, and photos keep the place they were taken only if you allow it. " +
        "The house stores them in its Pictures and Videos folders, where everyone in your household can see " +
        "them and where its features (search, and face recognition when it is on) can use them. Deleting " +
        "something on this phone never deletes it from the house."

/** This install's points: the phone chats' only where they are in the app
 *  (64-bit installs, [AssistantSupport]). */
internal val PRIVACY_POINTS: List<String> get() = privacyPoints(AssistantSupport.available)

/** Settings → About & updates (and the local shell's settings): privacy, and the policy. */
@Composable
internal fun PrivacyCard() {
    val context = LocalContext.current
    val toast = LocalToast.current
    PanelCard("Privacy", "What this app keeps, and where it goes.") {
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            PRIVACY_POINTS.forEach {
                Text(it, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
            }
            privacyPolicyLink()?.let { url ->
                TextButton(onClick = { if (!openWebLink(context, url)) toast("no browser found to open the privacy policy") }) {
                    Text("read the privacy policy", color = Domovoi.colors.brand)
                }
            }
        }
    }
}
