package com.domovoi.app.update

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.Transient
import com.domovoi.app.net.TokenScope
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

/**
 * "A newer Domovoi app is available from your server" (v1.0.0 plan,
 * owner decision 8, 2026-10-16).
 *
 * A household server hands out the signed app that `android/release.json`
 * in its checkout pins (domovoi/android_app.py). This decides, from the
 * server's answer and from facts about this install only, whether this
 * phone should hear about a newer one. The phone asks its own household
 * server and nothing else: never the internet (local-first).
 *
 * - The main app reads the dashboard's open `GET /api/devices/android-app`
 *   (web/backend/api/devices.py: the core's public view plus `join_url`);
 *   a room-mode phone reads the core's public `GET /v1/android-app` on the
 *   core it proved, with `join_url` = that core + `/join`.
 * - Never for a Google Play or F-Droid install (the store updates it), never for a
 *   debug build, and never when the release is signed by a key this install
 *   isn't (it couldn't install over it anyway: a self-built or Play-signed
 *   copy).
 * - Newer is the offered APK's own `version_code` above this install's:
 *   since per-ABI versionCodes (reproducible builds, 2026-11-14) each APK
 *   of a release has its own, base*10 + its ABI's digit, and the release's
 *   `version_code` is base*10. An answer without per-APK codes (a server
 *   on an older release) is compared by the release's code, as before.
 * - The APK offered is the first of this phone's own ABIs, in Android's
 *   order of preference, that the release carries; never a lesser one (a
 *   64-bit phone isn't moved to the 32-bit app, which has no on-device
 *   assistant).
 * - "Get the update" opens the server's join page (domovoi/join_page/) in
 *   the browser with `?abi=<that ABI>&update=1`, which puts that APK first.
 *   When the server knows the release but holds no checked copy for this
 *   phone, the notice says an admin can press "Download the app to this
 *   server", with no button (the phone can't do that for them).
 */

/** The release a server offers (`release` in its answer). */
@Serializable
data class OfferedRelease(
    @SerialName("version_name") val versionName: String = "",
    @SerialName("version_code") val versionCode: Long = 0,
    @SerialName("cert_sha256") val certSha256: String? = null,
)

/** One APK of it, and whether the server holds a checked copy.
 *  [versionCode] is its own (0 when the server names none: a release from
 *  before per-ABI codes). */
@Serializable
data class OfferedApk(
    val abi: String = "",
    val file: String = "",
    val size: Long = 0,
    val ready: Boolean = false,
    @SerialName("version_code") val versionCode: Long = 0,
)

/** A server's answer: the dashboard's `/api/devices/android-app`, or the
 *  core's `/v1/android-app` with [joinUrl] filled in by the caller.
 *  [server] is the address it was asked of (never read from the answer):
 *  the join page must be on that host ([AppUpdate.joinLink]). */
@Serializable
data class AppOffer(
    @SerialName("join_url") val joinUrl: String? = null,
    val release: OfferedRelease? = null,
    val apks: List<OfferedApk> = emptyList(),
    @Transient val server: String? = null,
)

/** What this install is, read once from the package manager ([InstallFacts]). */
data class ThisInstall(
    val versionCode: Long,
    val versionName: String,
    /** A debug build (FLAG_DEBUGGABLE): signed with a debug key, so a
     *  release can't install over it. */
    val debuggable: Boolean,
    /** The package that installed this app, if Android says. */
    val installer: String?,
    /** SHA-256 (lower-case hex) of each certificate this install is signed
     *  with, rotation history included. Empty when it couldn't be read. */
    val signerSha256: Set<String>,
    /** Build.SUPPORTED_ABIS: this phone's ABIs, most preferred first. */
    val supportedAbis: List<String>,
)

/** What the app has to say about updates. Only [Available] and
 *  [NotOnServer] ever show outside Settings → About & updates. */
sealed interface UpdateState {
    /** Installed by an app store that updates it itself: Google Play, or
     *  an F-Droid client ([store] names which, for the About line). */
    data class StoreManaged(val store: String) : UpdateState

    /** A debug build: never compared with release builds. */
    data object DebugBuild : UpdateState

    /** The server didn't answer, or answered something unreadable. */
    data object Unknown : UpdateState

    /** The server has no app release to offer. */
    data object NoRelease : UpdateState

    /** Nothing newer than this install ([installed]) on the server ([offered]). */
    data class UpToDate(val offered: String, val installed: String) : UpdateState

    /** A newer release, signed by a key this install is not. */
    data class OtherKey(val version: String) : UpdateState

    /** A newer release with nothing for this phone's processor. */
    data class NoApkForThisPhone(val version: String) : UpdateState

    /** A newer release this server holds for this phone. [link] opens its
     *  join page for [abi]; null when the server gave no address a phone
     *  can open. */
    data class Available(val version: String, val versionCode: Long, val abi: String, val link: String?) : UpdateState

    /** A newer release the server knows of but holds no copy of for this
     *  phone yet: an admin downloads it on the dashboard. */
    data class NotOnServer(val version: String, val versionCode: Long) : UpdateState
}

/** A notice dismissed: hidden until a higher [versionCode], or, for a
 *  release that wasn't on the server yet ([ready] false), until it is. */
data class Dismissal(val versionCode: Long, val ready: Boolean)

object AppUpdate {
    /** Google Play's installer package. */
    const val PLAY_STORE = "com.android.vending"

    /** The ABIs a release carries (domovoi/android_app.py ABIS). */
    val RELEASE_ABIS = listOf("arm64-v8a", "armeabi-v7a")

    /** The join page's path (domovoi/main.py GET /join). */
    const val JOIN_PATH = "/join"

    /** F-Droid clients. F-Droid publishes the same developer-signed APK
     *  as GitHub and the server, and updates it itself, as Play does.
     *  The privileged extension installs on the client's behalf. */
    val FDROID_CLIENTS = setOf(
        "org.fdroid.fdroid",
        "org.fdroid.fdroid.privileged",
        "org.fdroid.basic",
        "com.looker.droidify",
        "com.machiav3lli.fdroid",
    )

    /** The store that keeps this install up to date, by its installer
     *  package; null for a sideloaded or server-installed APK. */
    fun storeName(installer: String?): String? = when (installer) {
        PLAY_STORE -> "Google Play"
        in FDROID_CLIENTS -> "F-Droid"
        else -> null
    }

    fun isStoreManaged(installer: String?): Boolean = storeName(installer) != null

    fun isNewer(offered: Long, installed: Long): Boolean = offered > installed

    /** Two per-ABI codes (base*10 + digit, 9 digits) of one release: a phone
     *  on that release's 32-bit APK isn't told the 64-bit one is an update. */
    fun sameRelease(offered: Long, installed: Long): Boolean =
        offered >= 100_000_000 && installed >= 100_000_000 && offered / 10 == installed / 10

    /** The APK for this phone: the first of [supportedAbis] (Android's
     *  order of preference) that [apks] carries; null when none. */
    fun pickApk(supportedAbis: List<String>, apks: List<OfferedApk>): OfferedApk? =
        supportedAbis.firstNotNullOfOrNull { abi -> apks.firstOrNull { it.abi == abi && abi in RELEASE_ABIS } }

    /** The join page at [joinUrl] for [abi] as an update (`?abi=…&update=1`),
     *  or null unless [joinUrl] is an http(s) address of a join page on the
     *  host of [server], the server the phone asked (R7-APP-4: the answer
     *  comes from an open route over plain HTTP, so its link is not trusted
     *  to point anywhere else). Null gives the "on the dashboard" words. */
    fun joinLink(joinUrl: String?, abi: String, server: String?): String? {
        if (abi !in RELEASE_ABIS) return null
        val url = joinUrl?.trim()?.toHttpUrlOrNull() ?: return null
        if (url.encodedPath.trimEnd('/') != JOIN_PATH) return null
        if (!TokenScope.sameHost(TokenScope.baseOf(server), url)) return null
        return url.newBuilder()
            .encodedPath(JOIN_PATH)
            .query(null)
            .fragment(null)
            .addQueryParameter("abi", abi)
            .addQueryParameter("update", "1")
            .build()
            .toString()
    }

    fun decide(install: ThisInstall, offer: AppOffer?): UpdateState {
        storeName(install.installer)?.let { return UpdateState.StoreManaged(it) }
        if (install.debuggable) return UpdateState.DebugBuild
        if (offer == null) return UpdateState.Unknown
        val rel = offer.release ?: return UpdateState.NoRelease
        if (rel.versionName.isBlank() || rel.versionCode <= 0) return UpdateState.Unknown
        val apk = pickApk(install.supportedAbis, offer.apks)
        // The APK this phone would get, by its own code when the server
        // names one (per-ABI codes), else by the release's.
        val offered = apk?.versionCode?.takeIf { it > 0 } ?: rel.versionCode
        if (!isNewer(offered, install.versionCode) || sameRelease(offered, install.versionCode)) {
            return UpdateState.UpToDate(rel.versionName, install.versionName)
        }
        val cert = rel.certSha256?.trim()?.lowercase()
        if (!cert.isNullOrEmpty() && install.signerSha256.isNotEmpty() && cert !in install.signerSha256) {
            return UpdateState.OtherKey(rel.versionName)
        }
        if (apk == null) return UpdateState.NoApkForThisPhone(rel.versionName)
        if (!apk.ready) return UpdateState.NotOnServer(rel.versionName, offered)
        return UpdateState.Available(rel.versionName, offered, apk.abi, joinLink(offer.joinUrl, apk.abi, offer.server))
    }

    /** Whether [state] is a notice to show, given what was dismissed. */
    fun shows(state: UpdateState, dismissed: Dismissal?): Boolean = when (state) {
        is UpdateState.Available -> dismissed == null || state.versionCode > dismissed.versionCode ||
            (state.versionCode == dismissed.versionCode && !dismissed.ready)
        is UpdateState.NotOnServer -> dismissed == null || state.versionCode > dismissed.versionCode
        else -> false
    }

    /** What dismissing [state] remembers; null for a state with no notice. */
    fun dismissalFor(state: UpdateState): Dismissal? = when (state) {
        is UpdateState.Available -> Dismissal(state.versionCode, ready = true)
        is UpdateState.NotOnServer -> Dismissal(state.versionCode, ready = false)
        else -> null
    }

    /** The notice's words (Home, the room screen), for the two states that
     *  have one. */
    fun noticeText(state: UpdateState): String? = when (state) {
        is UpdateState.Available -> if (state.link != null) {
            "Domovoi ${state.version} is available from your server."
        } else {
            "Domovoi ${state.version} is available from your server: on the dashboard, Settings → Phones & browsers → " +
                "get the Domovoi app."
        }
        is UpdateState.NotOnServer -> "Domovoi ${state.version} is out, but your server doesn't hold it for this " +
            "phone yet. An admin can press “Download the app to this server” on the dashboard (Settings → Phones & browsers)."
        else -> null
    }

    /** Settings → About & updates's line, for every state. */
    fun aboutText(state: UpdateState): String = noticeText(state) ?: when (state) {
        is UpdateState.StoreManaged -> "Installed from ${state.store}, which keeps it up to date."
        UpdateState.DebugBuild -> "Debug build: it isn't compared with the release builds your server hands out."
        UpdateState.Unknown -> "Your server didn't say which app release it offers."
        UpdateState.NoRelease -> "Your server has no app release to offer yet."
        is UpdateState.UpToDate -> if (state.installed == state.offered || state.installed.isBlank()) {
            "Up to date: Domovoi ${state.offered}, the release your server offers."
        } else {
            "Up to date: this phone has Domovoi ${state.installed}; your server offers ${state.offered}."
        }
        is UpdateState.OtherKey -> "This copy of the app is signed with a different key from Domovoi's " +
            "releases, so Domovoi ${state.version} from your server can't install over it."
        is UpdateState.NoApkForThisPhone -> "Your server's Domovoi ${state.version} has no build for this " +
            "phone's processor."
        else -> ""
    }
}
