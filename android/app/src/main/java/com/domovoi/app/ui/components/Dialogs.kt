package com.domovoi.app.ui.components

import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.domovoi.app.ui.theme.Domovoi

/** window.confirm analog. */
@Composable
fun ConfirmDialog(
    title: String,
    body: String,
    confirmLabel: String = "confirm",
    destructive: Boolean = false,
    onConfirm: () -> Unit,
    onDismiss: () -> Unit,
    dismissLabel: String = "cancel",
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = Domovoi.colors.raised,
        title = { Text(title, style = MaterialTheme.typography.titleMedium) },
        // Scrolls: a long confirm (a forget's warning) is never cut off.
        text = {
            Text(
                body,
                style = MaterialTheme.typography.bodyMedium,
                color = Domovoi.colors.fgMuted,
                modifier = Modifier.verticalScroll(rememberScrollState()),
            )
        },
        confirmButton = {
            TextButton(onClick = { onConfirm(); onDismiss() }) {
                Text(confirmLabel, color = if (destructive) Domovoi.colors.err else Domovoi.colors.brand)
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text(dismissLabel, color = Domovoi.colors.fgMuted) }
        },
    )
}

/** window.prompt analog — used by documents/drawings for naming files. */
@Composable
fun PromptDialog(
    title: String,
    placeholder: String = "",
    initial: String = "",
    confirmLabel: String = "create",
    /** A line under the field (what will happen, where the file goes). */
    note: String? = null,
    /** Shown under the field in the error colour; the dialog stays open so the name can be fixed. */
    error: String? = null,
    /** While true the confirm button waits (a request is in flight). */
    working: Boolean = false,
    /** False: the caller closes the dialog itself (after the request succeeded). */
    dismissOnConfirm: Boolean = true,
    onConfirm: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    var value by remember { mutableStateOf(initial) }
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = Domovoi.colors.raised,
        title = { Text(title, style = MaterialTheme.typography.titleMedium) },
        text = {
            Column {
                OutlinedTextField(
                    value = value,
                    onValueChange = { value = it },
                    placeholder = { Text(placeholder, color = Domovoi.colors.fgSubtle) },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth().padding(top = 4.dp),
                )
                note?.let {
                    Text(
                        it, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted,
                        modifier = Modifier.padding(top = 6.dp),
                    )
                }
                error?.let {
                    Text(
                        it, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.err,
                        modifier = Modifier.padding(top = 6.dp),
                    )
                }
            }
        },
        confirmButton = {
            TextButton(
                enabled = !working,
                onClick = {
                    if (value.isNotBlank()) {
                        onConfirm(value.trim())
                        if (dismissOnConfirm) onDismiss()
                    }
                },
            ) { Text(confirmLabel, color = Domovoi.colors.brand) }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text("cancel", color = Domovoi.colors.fgMuted) }
        },
    )
}
