package com.domovoi.app.ui.screens.people

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.net.DeviceOwner
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.launch

/*
 * A person at the phone changing whose it is (owner decisions, 2026-11-30):
 * every path that moves the phone AWAY from a person is warned first, as
 * "This is not me" is ("not me", "it's X's instead", picking someone else
 * or nobody in Settings, "this is me" on someone else's phone); a first
 * claim on a phone nobody owns is not. When the phone holds on-phone chats
 * (the on-device assistant's, which belong to the phone), the warning is
 * followed by one question: keep them or delete them for good. Cancel there
 * calls the whole change off. Then the blocking refresh. The iPhone asks
 * the same in the same words.
 */

/** Whether changing the phone from [owner] to [target] (null: nobody) is
 *  warned: only when it moves the phone away from a person. */
internal fun ownerChangeWarned(owner: DeviceOwner?, target: Long?): Boolean = owner != null && owner.id != target

internal const val PHONE_CHATS_QUESTION =
    "This phone has chats saved only on it. Whoever uses this phone next can read them. Keep them, or delete them for good?"
internal const val PHONE_CHATS_KEEP = "Keep"
internal const val PHONE_CHATS_DELETE = "Delete"
internal const val PHONE_CHATS_CANCEL = "Cancel"

/** The warning's title: "This is not me" for nobody, else whose it becomes. */
internal fun ownerChangeTitle(toName: String?): String =
    if (toName == null) NOT_ME_TITLE else "Make this phone ${toName.ifBlank { "theirs" }}’s"

/** An owner change waiting on the person's answers: from [fromName] (whose
 *  it is now) to [toName] (null: nobody); [go] runs it, saying whether the
 *  on-phone chats are to be deleted. */
internal class OwnerChangeRequest(val fromName: String, val toName: String?, val go: (deleteChats: Boolean) -> Unit)

/** The steps of one warned change, as Compose state; pure enough to test. */
internal class OwnerChangeFlow(
    private val chatsHeld: suspend () -> Boolean,
    private val go: (deleteChats: Boolean) -> Unit,
    private val cancel: () -> Unit,
) {
    enum class Step { Warn, Checking, Chats, Done }

    var step by mutableStateOf(Step.Warn)
        private set

    /** "Continue" on the warning: the chats question when there are any,
     *  else the change goes ahead (nothing to delete). */
    suspend fun continueAfterWarning() {
        if (step != Step.Warn) return
        step = Step.Checking
        if (runCatching { chatsHeld() }.getOrDefault(false)) step = Step.Chats else finish(false)
    }

    fun keep() = finish(false)

    fun delete() = finish(true)

    /** Cancel, at either step: nothing changes. */
    fun cancelAll() {
        if (step == Step.Done) return
        step = Step.Done
        cancel()
    }

    private fun finish(deleteChats: Boolean) {
        if (step == Step.Done) return
        step = Step.Done
        go(deleteChats)
    }
}

/** The warning, then (when the phone holds on-phone chats) the keep-or-
 *  delete question, for [request]; [onClose] when it ends either way. */
@Composable
internal fun OwnerChangeDialogs(request: OwnerChangeRequest, onClose: () -> Unit) {
    val app = LocalApp.current
    val scope = rememberCoroutineScope()
    val flow = remember(request) {
        OwnerChangeFlow(
            chatsHeld = { app.phoneChatsHeld() },
            go = { delete -> onClose(); request.go(delete) },
            cancel = onClose,
        )
    }
    when (flow.step) {
        OwnerChangeFlow.Step.Warn, OwnerChangeFlow.Step.Checking -> AlertDialog(
            onDismissRequest = { flow.cancelAll() },
            containerColor = Domovoi.colors.raised,
            title = { Text(ownerChangeTitle(request.toName), style = MaterialTheme.typography.titleMedium) },
            text = { Text(notMeWarning(request.fromName), style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgMuted) },
            confirmButton = {
                TextButton(enabled = flow.step == OwnerChangeFlow.Step.Warn, onClick = { scope.launch { flow.continueAfterWarning() } }) {
                    Text(NOT_ME_CONTINUE, color = Domovoi.colors.err)
                }
            },
            dismissButton = { TextButton(onClick = { flow.cancelAll() }) { Text(NOT_ME_CANCEL, color = Domovoi.colors.fgMuted) } },
        )
        OwnerChangeFlow.Step.Chats -> AlertDialog(
            onDismissRequest = { flow.cancelAll() },
            containerColor = Domovoi.colors.raised,
            title = { Text("Chats on this phone", style = MaterialTheme.typography.titleMedium) },
            text = { Text(PHONE_CHATS_QUESTION, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgMuted) },
            confirmButton = {
                Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    TextButton(onClick = { flow.cancelAll() }) { Text(PHONE_CHATS_CANCEL, color = Domovoi.colors.fgMuted) }
                    TextButton(onClick = { flow.delete() }) { Text(PHONE_CHATS_DELETE, color = Domovoi.colors.err) }
                    TextButton(onClick = { flow.keep() }) { Text(PHONE_CHATS_KEEP, color = Domovoi.colors.brand) }
                }
            },
        )
        OwnerChangeFlow.Step.Done -> {}
    }
}
