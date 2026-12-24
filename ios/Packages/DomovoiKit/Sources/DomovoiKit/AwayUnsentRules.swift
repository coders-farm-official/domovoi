import Foundation

/// The words and the small decisions of the away outbox's screens
/// (`AwayUnsent.kt`, `ChatHome.kt` on Android), kept apart from the model so
/// a test can pin each.
extension AwayStrings {
    /// The headline under a message that never reached the house and that no
    /// try wrote. (The whole line is a label; the tap is "Send now".)
    public static let notSentHeadline = "Not sent"
    /// Past the house's memory of client ids (23 hours): sending again could
    /// show it twice, so the phone says so.
    public static let mayBeThere = "May already be in the chat. Check before sending it again"
    public static let pictureNotKept = "The picture wasn't kept. Sending it now sends the words only."
    public static let pictureLost = "The picture wasn't kept, so there is nothing to send."
    public static let cantSendAsIs = "Your house can't take this message as it is."
    /// The phone couldn't keep a copy (or already holds the most it keeps:
    /// nothing old is thrown out to make room).
    public static let notKept = "This phone couldn't save a copy. If the app closes before it's sent, it's lost."
    public static let pictureNotSaved = "This phone couldn't save a copy of the picture. If the app closes before it's sent, only the words are kept."
    public static let chatMoved = "That chat is gone. Your message is saved for a new chat."
    public static let notSavedNotSent = "This phone couldn't save your message, so it wasn't sent."
    public static let othersKeptForNew = "Your other unsent messages are still saved under a new chat."
    public static let deleteNotSaved = "This phone couldn't save that delete, so the message may come back."
    public static let sendNow = "Send now"
    public static let deleteUnsent = "Delete"
    public static let deleteUnsentTitle = "Delete this message?"
    public static let deleteUnsentBody = "It was never sent. Deleting it removes it from this phone."
    public static func sendAll(_ count: Int) -> String { "Send all (\(count))" }
    /// Said under the list's "not sent" lines.
    public static let unsentHint = "Saved on this phone for \(AwayKeptStore.keepDays) days. Nothing is sent until you open it and tap Send now."
    public static let unsentNotSetUpHint = "Saved on this phone for \(AwayKeptStore.keepDays) days. To send, set up chat from away again in Settings, at home."
    public static func unsentLine(count: Int, title: String) -> String {
        "\(count) \(count == 1 ? "message" : "messages") not sent · \(title)"
    }
}

/// A chat with messages written away that haven't reached the house
/// (`chatID` nil: a chat not made yet).
public struct AwayUnsentChat: Equatable, Sendable, Identifiable {
    public let chatID: Int64?
    public let title: String
    public let count: Int
    public let preview: String
    public var id: Int64 { chatID ?? -1 }

    /// The list's lines, the chat with the oldest message first.
    public static func chats(of kept: [KeptMessage], newChatTitle: String) -> [AwayUnsentChat] {
        let sorted = kept.sorted { $0.queuedAt < $1.queuedAt }
        var order: [Int64?] = []
        var groups: [Int64?: [KeptMessage]] = [:]
        for m in sorted {
            if groups[m.chatId] == nil { order.append(m.chatId) }
            groups[m.chatId, default: []].append(m)
        }
        return order.map { id in
            let ms = groups[id] ?? []
            let title = ms.compactMap { $0.chatTitle }.first { !$0.trimmingCharacters(in: .whitespaces).isEmpty } ?? newChatTitle
            let first = ms.first?.text.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            let preview = String((first.isEmpty ? "a picture" : first).replacingOccurrences(of: "\n", with: " ").prefix(80))
            return AwayUnsentChat(chatID: id, title: title, count: ms.count, preview: preview)
        }
    }
}

enum AwayUnsentRules {
    /// The headline under a message that didn't go, by what is known of it.
    static func headline(mayHaveBeenSent: Bool, writtenAt: Int64?, now: Int64) -> String {
        if mayHaveBeenSent, let writtenAt, now - writtenAt > AwayKeptStore.dedupSafeMs { return AwayStrings.mayBeThere }
        if mayHaveBeenSent { return AwayStrings.mayHaveBeenSent }
        return AwayStrings.notSentHeadline
    }
}
