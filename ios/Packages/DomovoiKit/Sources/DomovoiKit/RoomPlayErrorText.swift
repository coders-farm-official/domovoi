import Foundation

// ===========================================================================
// A failed play in a room, in words a person can read (1.5.0)
// ===========================================================================
//
// After a failed "Play on…", cast, play in a room or add to a queue, the
// house's own `detail` is shown only when it is one of the house's plain
// sentences ("The music player in the garage can't find …"). Anything that
// reads like a log line ("MPD error: No such song", "ConnectionRefusedError:
// [Errno 111] …", "error: timeout") is replaced by one fixed sentence. The
// Android app applies the same rule with the same sentence.

/// What a failed play in a room says when the house gave no sentence a person
/// can read.
public let roomPlayFallback = "The house couldn't play it there. Try again."

/// Whether `detail` reads like a technical message rather than a sentence of
/// the house's: an "error:" prefix anywhere (any case), a mention of MPD, an
/// exception-like name (an identifier ending in `Error` or `Exception`, such
/// as `KeyError` or `ConnectionRefusedError`), a `Traceback`, or an `[Errno …]`.
public func looksTechnical(_ detail: String) -> Bool {
    let patterns: [(String, NSRegularExpression.Options)] = [
        (#"error\s*:"#, [.caseInsensitive]),
        (#"\bmpd\b"#, [.caseInsensitive]),
        (#"traceback"#, [.caseInsensitive]),
        (#"\berrno\b"#, [.caseInsensitive]),
        // Case-sensitive: "KeyError", not the plain word "error".
        (#"\b[A-Za-z_][A-Za-z0-9_]*(?:Error|Exception)\b"#, []),
    ]
    let range = NSRange(detail.startIndex..., in: detail)
    return patterns.contains { pattern, options in
        (try? NSRegularExpression(pattern: pattern, options: options))?
            .firstMatch(in: detail, options: [], range: range) != nil
    }
}

/// The house's detail after a failed play in a room, as shown: the detail
/// itself when it is a plain sentence, else ``roomPlayFallback`` (also for a
/// blank or missing one).
public func roomPlayErrorText(_ detail: String?) -> String {
    guard let said = detail?.trimmingCharacters(in: .whitespacesAndNewlines),
          !said.isEmpty, !looksTechnical(said) else { return roomPlayFallback }
    return said
}

/// ``houseFailure(_:_:)`` for a play in a room or an add to a queue: the
/// house's sentence goes through ``roomPlayErrorText(_:)``; a refusal without
/// one, and a failure that never reached the house, read as before.
public func roomPlayFailure(_ error: DomovoiError, _ words: (String) -> String) -> String {
    if let said = error.houseSentence { return roomPlayErrorText(said) }
    return houseFailure(error, words)
}
