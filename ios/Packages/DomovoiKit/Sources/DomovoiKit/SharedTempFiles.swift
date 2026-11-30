import Foundation

/// The temp folders a file passes through on its way out of the app: a chat
/// attachment shared (``chatShare``), a generated picture shared
/// (``imageShare``), a library file saved to the phone
/// (``FileSaveModel/spool``). Each holds a copy of something of the person
/// the phone was for, so none may outlive a change of owner (core-0190 #4):
/// all three are emptied by the full refresh behind the blocking screen
/// (``ShellModel/finishOwnerChange(changed:registerAgain:)``) and at launch,
/// as Android does with its share cache.
public enum SharedTempFiles {

    /// A chat attachment handed to the share sheet.
    public static let chatShare = "chat-share"
    /// A generated picture handed to the share sheet.
    public static let imageShare = "imagegen-share"

    /// Every folder this clears, under `root` (the app's temp folder).
    public static func folders(in root: URL = FileManager.default.temporaryDirectory) -> [URL] {
        [chatShare, imageShare, FileSaveModel.spool].map {
            root.appendingPathComponent($0, isDirectory: true)
        }
    }

    /// A new file named `name` (hardened, ``FileSaveModel/safeName(_:)``) in
    /// a folder of its own under `kind`, so two shares with one name never
    /// overwrite each other. The folder is made; the file is not.
    @MainActor
    public static func newFile(kind: String, named name: String,
                               in root: URL = FileManager.default.temporaryDirectory) throws -> URL {
        let folder = root
            .appendingPathComponent(kind, isDirectory: true)
            .appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        return folder.appendingPathComponent(FileSaveModel.safeName(name), isDirectory: false)
    }

    /// Empty them all. Never throws: a folder that isn't there is already
    /// empty.
    public static func clear(in root: URL = FileManager.default.temporaryDirectory) {
        for folder in folders(in: root) { try? FileManager.default.removeItem(at: folder) }
    }
}
