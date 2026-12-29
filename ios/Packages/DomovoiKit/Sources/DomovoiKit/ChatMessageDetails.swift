import Foundation

/// What a chat message's **details** say, and what is drawn under it.
///
/// The owner's rule (2026-12-28, every chat surface): the model that answered
/// goes only in a message's details, never as a line under each reply.
/// Android's `detailRows` (`ChatMessageActions.kt:127`) is the shape: label and
/// value rows in order, a fact the message lacks left out. This is the small
/// half of it: ``ChatStats`` keeps two of its twenty-three fields on the
/// phone, so the timing and token rows have nothing to say yet.
public enum ChatMessageDetails {

    /// One row of the details sheet.
    public struct Row: Equatable, Sendable {
        public let label: String
        public let value: String
        public init(_ label: String, _ value: String) {
            self.label = label
            self.value = value
        }
    }

    /// The sheet's title, Android's own words.
    public static let title = "message details"
    /// The long-press menu's item.
    public static let menuDetails = "details"
    /// The long-press menu's copy item.
    public static let menuCopy = "copy"

    /// The small line under a message: **which install sent it, and nothing
    /// else.** The model is not here (it is in ``rows(for:threadID:timeZone:)``).
    /// Nil when there is nothing to say.
    public static func attribution(for message: ChatLiveMessage) -> String? {
        message.device?.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty
    }

    /// The details, in Android's order. A fact the message lacks is left out.
    public static func rows(
        for message: ChatLiveMessage,
        threadID: Int64?,
        timeZone: TimeZone = .current
    ) -> [Row] {
        let mine = message.role == "user"
        var rows: [Row] = [Row("from", mine ? "you" : "domovoi")]
        if let sent = sentLine(message.createdAt, timeZone: timeZone) {
            rows.append(Row("sent", sent))
        }
        if mine, let device = attribution(for: message) {
            rows.append(Row("device", device))
        }
        if !mine, let model = message.model?.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty {
            rows.append(Row("model", modelLine(model, message: message)))
        }
        rows.append(Row("length", lengthLine(message.content)))
        if let error = message.error?.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty {
            rows.append(Row("error", error))
        }
        let thread = threadID.map { "thread #\($0)" }
        switch (message.id, thread) {
        case let (id?, thread?): rows.append(Row("message", "#\(id) in \(thread)"))
        case let (id?, nil): rows.append(Row("message", "#\(id)"))
        case let (nil, thread?): rows.append(Row("message", "\(thread) (not saved yet)"))
        case (nil, nil): break
        }
        return rows
    }

    /// The model row's value: the name and why it answered, in the
    /// dashboard's words (`chat_details.js`). A letter photo names two models,
    /// the one that read the picture and the one that explained it; a failed
    /// one stores only the reader, and not which step failed; and when no
    /// words were read, nothing was explained.
    static func modelLine(_ model: String, message: ChatLiveMessage) -> String {
        let role = message.stats?.modelRole
        if role == "letter" {
            let reader = message.stats?.visionModel?.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty
            guard let reader else { return "\(model) (vision model: letter photo, not finished)" }
            let read = "\(reader) (vision model: read the picture)"
            if message.docReadNothing { return read }
            return "\(read) · \(model) (chat model: explained it)"
        }
        let why: String
        switch role {
        case "chat": why = " (chat model)"
        case "vision": why = " (vision model: images attached)"
        case "override": why = " (chosen for this message)"
        case "documents": why = " (chat model: answered from the attached documents)"
        case "lookup": why = " (chat model: answered from what was looked up)"
        case "draft": why = " (chat model: wrote the draft)"
        case "video": why = " (chat model: about the video)"
        default: why = ""
        }
        return model + why
    }

    /// `1 character · 1 word · 1 line`, Android's `lengthLine`.
    static func lengthLine(_ text: String) -> String {
        let words = text.split(whereSeparator: { $0.isWhitespace }).count
        var trimmed = Substring(text)
        while let last = trimmed.last, last.isWhitespace { trimmed = trimmed.dropLast() }
        let lines = text.isEmpty ? 0 : trimmed.filter { $0 == "\n" }.count + 1
        let chars = text.count
        func unit(_ n: Int, _ one: String, _ many: String) -> String { "\(n) \(n == 1 ? one : many)" }
        return [unit(chars, "character", "characters"), unit(words, "word", "words"), unit(lines, "line", "lines")]
            .joined(separator: " · ")
    }

    private static func sentLine(_ iso: String?, timeZone: TimeZone) -> String? {
        guard let iso else { return nil }
        let plain = ISO8601DateFormatter()
        let fractional = ISO8601DateFormatter()
        fractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        guard let date = fractional.date(from: iso) ?? plain.date(from: iso) else { return nil }
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = timeZone
        f.dateFormat = "EEE d MMM yyyy, H:mm:ss"
        return f.string(from: date)
    }
}

private extension String {
    var nilIfEmpty: String? { isEmpty ? nil : self }
}
