package com.domovoi.app.backup

import com.domovoi.app.net.IdentityGate
import com.domovoi.app.net.IdentityVerdict
import com.domovoi.app.net.TokenScope
import java.io.IOException

/*
 * Which house a backup may go to (security round 8, R8-ANDROID-BACKUP-1 and
 * -2). Backup is set up for ONE house, named by the identity this phone
 * pinned for it, and runs only to a house that has just PROVED that identity
 * (the app's identity gate): a house with no pin, or one that doesn't prove
 * its pinned key, gets nothing, and the reason is said.
 */
sealed interface BackupTarget {
    /** The active house proved its pinned key: [house] is its settings key. */
    data class Ready(val server: String, val house: String) : BackupTarget

    /** No house is saved. */
    data object NoHouse : BackupTarget

    /** The house can't be reached now (paused until home). */
    data object Away : BackupTarget

    /** The house did not prove its pinned identity: nothing is backed up to it. [house] is its key when the phone pins one. */
    data class NotProved(val detail: String, val house: String?) : BackupTarget
}

object BackupTargets {
    /** Pure: what a [verdict] for the house at [server], pinned as [pin], allows. */
    fun decide(server: String, pin: String?, verdict: IdentityVerdict?, houseKeyOf: (String?) -> String?): BackupTarget {
        if (server.isBlank()) return BackupTarget.NoHouse
        val key = houseKeyOf(pin)
        return when {
            pin == null -> BackupTarget.NotProved(BackupWords.NOT_PROVED_NO_PIN, null)
            verdict is IdentityVerdict.Verified && verdict.fingerprint == pin && key != null -> BackupTarget.Ready(server, key)
            verdict is IdentityVerdict.Mismatch -> BackupTarget.NotProved(BackupWords.NOT_PROVED_MISMATCH, key)
            else -> BackupTarget.NotProved(BackupWords.NOT_PROVED, key)
        }
    }

    /** Asks the identity gate (blocking: probes the house) and decides. */
    fun resolve(
        store: BackupStore,
        identity: IdentityGate,
        server: String,
        pinFingerprint: (String) -> String?,
    ): BackupTarget {
        val clean = server.trim().trimEnd('/')
        if (clean.isBlank()) return BackupTarget.NoHouse
        val base = TokenScope.baseOf(clean) ?: return BackupTarget.NoHouse
        val pin = pinFingerprint(clean)
        val verdict = try {
            identity.verdictFor(base)
        } catch (e: IOException) {
            return BackupTarget.Away
        }
        return decide(clean, pin, verdict) { store.houseFor(clean, it) }
    }

    /** What a worker run does. */
    sealed interface RunDecision {
        data class Run(val server: String, val house: String, val settings: BackupSettings) : RunDecision
        /** Nothing to do (not set up, not this house's automatic backup, paused). */
        data object Nothing : RunDecision
        /** Nothing is sent; [report] (kept under [house]) tells why. */
        data class Blocked(val house: String, val report: BackupReport) : RunDecision
    }

    /**
     * Whether a run for [target] goes ahead, from what that house is set up
     * with ([settingsOf]). A house not set up, or whose automatic backup is
     * off for an automatic run, gets nothing; a house that isn't proved gets
     * nothing and, when it is set up, a report saying why.
     */
    fun forRun(target: BackupTarget, settingsOf: (String) -> BackupSettings, auto: Boolean, now: Long): RunDecision = when (target) {
        is BackupTarget.Ready -> {
            val s = settingsOf(target.house)
            if (s.folders.isEmpty() || (auto && !s.auto)) RunDecision.Nothing else RunDecision.Run(target.server, target.house, s)
        }
        is BackupTarget.NotProved ->
            if (target.house != null && settingsOf(target.house).folders.isNotEmpty()) {
                RunDecision.Blocked(target.house, BackupReport(Outcome.NOT_PROVED, target.detail, startedAt = now, finishedAt = now))
            } else RunDecision.Nothing
        BackupTarget.NoHouse, BackupTarget.Away -> RunDecision.Nothing
    }
}
