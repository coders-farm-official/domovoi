package com.domovoi.app

import android.app.Application
import android.content.pm.ApplicationInfo
import android.os.StrictMode
import coil.ImageLoader
import com.domovoi.app.player.CoverArt
import coil.ImageLoaderFactory
import coil.disk.DiskCache
import coil.memory.MemoryCache
import com.domovoi.app.alerts.HelpNotifier
import com.domovoi.app.alerts.IncidentNotifier
import com.domovoi.app.alerts.RoomBatteryNotifier
import com.domovoi.app.alerts.TimerNotifier
import com.domovoi.app.diagnostics.Diagnostics
import com.domovoi.app.net.DeviceDownloads
import com.domovoi.app.net.NetworkWatch
import com.domovoi.app.net.HouseholdLock
import com.domovoi.app.roommode.RoomStore

class DomovoiApplication : Application(), ImageLoaderFactory {
    lateinit var container: AppContainer
        private set

    override fun onCreate() {
        super.onCreate()
        // First, so a crash anywhere below is recorded too.
        Diagnostics.install(this)
        if ((applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE) != 0) watchMainThreadIo()
        TimerNotifier.createChannel(this)
        IncidentNotifier.createChannel(this)
        HelpNotifier.createChannel(this)
        RoomBatteryNotifier.createChannel(this)
        com.domovoi.app.friendhouses.FriendHouseNotifier.createChannel(this)
        com.domovoi.app.alerts.ClaimWaitingNotifier.createChannel(this)
        // Before anything can make a request: in room mode the household
        // token goes on none (net/HouseholdLock.kt).
        HouseholdLock.roomModeActive = RoomStore.isActive(this)
        // Whether this phone has the memory for the on-device chat model:
        // decides whether Chat is offered where no server can chat.
        com.domovoi.app.assistant.AssistantSupport.memory =
            runCatching { com.domovoi.app.assistant.DeviceTiers.read(this) }.getOrNull()
        container = AppContainer(this)
        // A new network — a different default, the Wi-Fi under a VPN, new
        // addresses on the same one — means the saved server proves itself
        // again before the household token goes to it (net/IdentityGate.kt,
        // A6-03). The watch's fingerprint is what every verdict is keyed to.
        NetworkWatch.start(this, container.network)
        // A token-bearing save queued by an earlier process that is waiting
        // for a network must not resume on whichever comes next.
        DeviceDownloads.atStart(this)
        // Room mode (roommode/): the household side stays off until the
        // person exits room mode. The state socket and the alerts are not
        // started; the timer receivers stand down (the chain and the
        // mirrored alarms were cancelled on entry, TimerAlerts.
        // pauseForRoomMode); and no request carries the household token
        // whatever starts it (HouseholdLock, DeviceAuthInterceptor).
        if (!RoomStore.isActive(this)) {
            container.bus.start()
            container.alerts.start()
            container.containerAlerts.start()
            container.helpAlerts.start()
            container.batteryAlerts.start()
            container.friendHouses.start()
            container.claimWaiting.start()
        }
        // The Now Playing widgets show this process's state (nothing played
        // yet, or room mode) and follow room mode from here on; the media
        // session keeps them in step once something plays.
        com.domovoi.app.widget.NowPlayingWidgets.start(this)
        // Earlier crashes and Android's exit history, read off the main thread.
        Diagnostics.onLaunch(this)
    }

    /**
     * Debug builds only: log (never crash on) network and disk work on the
     * main thread, so a blocking call that sneaks back onto it shows up in
     * logcat as a StrictMode line while it is being developed. Release
     * builds never install this.
     */
    private fun watchMainThreadIo() {
        StrictMode.setThreadPolicy(
            StrictMode.ThreadPolicy.Builder()
                .detectNetwork()
                .detectDiskReads()
                .detectDiskWrites()
                .penaltyLog()
                .build(),
        )
    }

    /**
     * Cover art and thumbnails come from the same Domovoi as everything
     * else, so Coil fetches through the app's own OkHttpClient rather than a
     * private one: its requests carry the household device token
     * (DeviceAuthInterceptor) and follow the same cleartext policy as every
     * other request (net/CleartextPolicy.kt). Without this Coil would build a
     * client of its own and its requests would be the only unauthenticated —
     * and unpoliced — ones the app makes. Coil's copy of that client adds
     * one interceptor, CoverArt.revalidate: a cover kept on disk is shown
     * only once the server says it hasn't changed (a cover can change inside
     * its file, V058). The copy shares the client's connections.
     */
    override fun newImageLoader(): ImageLoader =
        ImageLoader.Builder(this).okHttpClient {
            container.api.http.newBuilder().addInterceptor(CoverArt.revalidate).build()
        }
            // Photos (1.6.0) draws thousands of thumbnails a scroll: the
            // caches are bounded here, not left to the library's defaults.
            // Decoded pictures: a fifth of the app's memory. On disk: the
            // folder Coil always used, at most IMAGE_DISK_CACHE_BYTES; the
            // server's thumbnails carry an ETag, so a kept one is asked
            // about (304), not fetched again.
            .memoryCache { MemoryCache.Builder(this).maxSizePercent(IMAGE_MEMORY_SHARE).build() }
            .diskCache { DiskCache.Builder().directory(cacheDir.resolve("image_cache")).maxSizeBytes(IMAGE_DISK_CACHE_BYTES).build() }
            .build()

    companion object {
        /** The share of the app's memory decoded pictures may hold. */
        const val IMAGE_MEMORY_SHARE = 0.20

        /** The most the picture cache keeps on disk. */
        const val IMAGE_DISK_CACHE_BYTES = 256L * 1024 * 1024
    }
}
