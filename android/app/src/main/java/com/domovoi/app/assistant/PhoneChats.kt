package com.domovoi.app.assistant

import com.domovoi.app.assistant.docs.ChatDocStore
import com.domovoi.app.assistant.drafts.PhoneDraftStore
import java.io.File

/**
 * On-phone chats: the on-device assistant's conversations, with the
 * documents and drafts attached to them, all in the app's own files. They
 * belong to the PHONE, not to a person, and nothing deletes them on its
 * own (owner decision): only a person at the phone who changes whose it is
 * and answers "Delete" to [com.domovoi.app.ui.screens.people.PHONE_CHATS_QUESTION]
 * (or clears them in the assistant). An admin moving or releasing the
 * phone leaves them exactly as they are.
 */
object PhoneChats {
    fun conversations(filesDir: File) = ConversationStore(File(filesDir, "assistant"))

    /** Whether the phone holds any on-phone chat. Reads files: off the main thread. */
    fun held(filesDir: File): Boolean = conversations(filesDir).list().isNotEmpty()

    /** Delete every on-phone chat, its documents and drafts, for good.
     *  True when all of it went. Off the main thread. */
    fun deleteAll(filesDir: File): Boolean = listOf(
        conversations(filesDir).clearAll(),
        ChatDocStore(File(filesDir, "chat-docs/attachments")).clearAll(),
        PhoneDraftStore(File(filesDir, "chat-docs/drafts")).clearAll(),
    ).all { it }
}
