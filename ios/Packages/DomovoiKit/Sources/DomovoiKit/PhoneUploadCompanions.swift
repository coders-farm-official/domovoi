import Foundation

/// What goes into Pictures beside a photo sent from Files' "Your device"
/// (HEIC-ON-PHONE §2, "Files upload"; owner answer Q1, core-0233):
///
/// * **A JPEG copy** of a HEIC, HEIF or iPhone ProRAW, the same copy phone
///   backup makes (``PhoneBackupJpeg``: at most 4096 px, upright, sRGB,
///   quality 0.85, dates and place kept, nothing else), so the house can
///   show a photo it can't read itself.
/// * **The latest edit** of a photo from the library, as one JPEG (a
///   JPEG render goes as it is, anything else is converted; one this phone
///   can't convert goes as it is with its own extension, so an edit is never
///   lost), as phone backup sends it.
///
/// Named as phone backup names them, so the house pairs the three by name:
/// `IMG_1.HEIC` → `IMG_1.jpg` and `IMG_1-edited.jpg`, or, when the copy's
/// plain name is already a file in that folder (any case, as the house
/// pairs), the whole name plus the suffix: `IMG_1.HEIC.jpg`,
/// `IMG_1.HEIC-edited.jpg` (``PhoneBackupRules/copyPath(for:taken:)``,
/// ``PhoneBackupRules/editPath(for:copy:taken:)``). The names are built on
/// the name the photo **got** on the house (`IMG_1 (1).HEIC` after a
/// `keep_both`), never the one it was sent under.
///
/// It is a one-off copy into a folder the person picked, so unlike backup
/// nothing is replaced later and there is no ledger: an edit made after the
/// upload stays on the phone until the photo is sent again. Every other
/// library gets the file as it is (``applies(to:)``).
public enum PhoneUploadCompanions {

    /// How one of the two went.
    public enum Outcome: Equatable, Sendable {
        /// There was nothing to send: not a HEIC, HEIF or ProRAW; no edit.
        case none
        /// Sent, under this name in the folder.
        case sent(String)
        /// This phone couldn't make the JPEG (a damaged or unreadable file).
        case notMade
        /// The phone couldn't read it, or the house didn't take it.
        case failed
    }

    public struct Result: Equatable, Sendable {
        public var copy: Outcome
        public var edit: Outcome

        public init(copy: Outcome = .none, edit: Outcome = .none) {
            self.copy = copy
            self.edit = edit
        }
    }

    /// What it needs from the outside, so a test can be the house.
    public struct Seams: Sendable {
        /// `POST /api/files/upload-check` for these names in the folder:
        /// which of them are already there.
        public let existing: @Sendable (_ names: [String]) async throws -> [String]
        /// One file into the folder under `name`; the house's answer.
        public let send: @Sendable (_ name: String, _ file: URL, _ contentType: String) async throws -> Data
        public let converter: any PhoneBackupConverting
        /// A fresh temporary file for a JPEG (deleted here once sent).
        public let tempFile: @Sendable () throws -> URL

        public init(
            existing: @escaping @Sendable ([String]) async throws -> [String],
            send: @escaping @Sendable (String, URL, String) async throws -> Data,
            converter: any PhoneBackupConverting = PhoneBackupImageIOConverter(),
            tempFile: @escaping @Sendable () throws -> URL = {
                PhoneUploadSpool.fileURL(in: try PhoneUploadSpool.directory(), for: "copy.jpg")
            }
        ) {
            self.existing = existing
            self.send = send
            self.converter = converter
            self.tempFile = tempFile
        }
    }

    /// The library and folder when an upload to `dest` gets companions:
    /// Pictures, at its root or in any folder in it. Nil for everything
    /// else, which gets the file as it is.
    public static func applies(to dest: PhoneUploadDest) -> (libraryID: String, folder: String)? {
        guard case .library(let id, _, let folder) = dest, id == PhoneUploadLibraries.pictures else { return nil }
        return (id, folder)
    }

    /// The names `upload-check` is asked about: the copy's and the edit's
    /// plain names, in every case the house could hold them under. The house
    /// pairs names case-insensitively, but its folders (on Linux) don't, so a
    /// camera's `IMG_1.JPG` beside `IMG_1.HEIC` has to be asked for as
    /// itself to be found.
    public static func namesToAsk(stored: String, edit: Bool) -> [String] {
        let ext = PhoneBackupRules.fileExtension(of: stored)
        let stem = ext.isEmpty ? stored : String(stored.dropLast(ext.count + 1))
        var out: [String] = []
        var seen = Set<String>()
        func add(_ s: String) { if seen.insert(s).inserted { out.append(s) } }
        let stems = [stem, stem.lowercased(), stem.uppercased()]
        for s in stems {
            for e in casings("jpg") { add("\(s).\(e)") }
        }
        if edit {
            for s in stems {
                for e in casings("jpg") {
                    add("\(s)-edited.\(e)")
                    add("\(s)-EDITED.\(e)")
                }
            }
        }
        return out
    }

    /// Every upper/lower casing of a short ASCII word (`jpg`: 8 of them).
    static func casings(_ word: String) -> [String] {
        let letters = Array(word.lowercased())
        guard letters.count <= 4 else { return [word.lowercased(), word.uppercased()] }
        return (0..<(1 << letters.count)).map { mask in
            String(letters.enumerated().map { i, c in mask & (1 << i) != 0 ? Character(c.uppercased()) : c })
        }
    }

    /// Send what goes beside the photo just saved as `stored` (its last
    /// segment): its JPEG copy, then its edit (the original went first, so
    /// stopping between them leaves the photo safe).
    ///
    /// - Parameters:
    ///   - original: the photo's bytes on this phone, still readable.
    ///   - uti: the type PhotoKit gave it (ProRAW: `com.adobe.raw-image`).
    ///   - fromPhotoLibrary: only a library asset can be a ProRAW.
    ///   - edit: the edit's render, nil when there is none. Released here.
    ///
    /// Throws only `CancellationError` (the screen went, or the house
    /// changed): every other failure is in the ``Result``.
    public static func send(
        original: URL,
        uti: String?,
        fromPhotoLibrary: Bool,
        stored: String,
        edit: PhoneUploadFile?,
        seams: Seams
    ) async throws -> Result {
        defer { edit?.release() }
        let plan = PhoneBackupRules.copyPlan(head: PhoneBackupEngine.head(original), uti: uti,
                                             fromPhotoLibrary: fromPhotoLibrary)
        var result = Result()
        guard plan != .none || edit != nil else { return result }

        // What is in the folder already. A house that can't say (an older
        // one, or a refusal) is taken as holding none of them: the upload's
        // own `keep_both` then keeps both, which is never a lost file.
        var taken: Set<String>
        do {
            taken = Set(try await seams.existing(namesToAsk(stored: stored, edit: edit != nil)).map { $0.lowercased() })
        } catch is CancellationError {
            throw CancellationError()
        } catch {
            taken = []
        }
        taken.insert(stored.lowercased())

        var copyName: String?
        if plan != .none {
            let name = PhoneBackupRules.copyPath(for: stored, taken: taken)
            copyName = name
            taken.insert(name.lowercased())
            result.copy = try await sendConverted(original, plan: plan, as: name, seams: seams)
        }

        if let edit {
            result.edit = try await sendEdit(edit.url, stored: stored, copy: copyName, taken: taken, seams: seams)
        }
        return result
    }

    /// The copy: made, sent, and its temporary file gone.
    static func sendConverted(_ source: URL, plan: PhoneBackupRules.CopyPlan, as name: String,
                              seams: Seams) async throws -> Outcome {
        let out: URL
        do { out = try seams.tempFile() } catch { return .notMade }
        defer { try? FileManager.default.removeItem(at: out) }
        guard await convert(source, plan: plan, to: out, with: seams.converter) else { return .notMade }
        return try await post(out, as: name, contentType: "image/jpeg", seams: seams)
    }

    /// The edit: one JPEG when this phone can make one, else as it is.
    static func sendEdit(_ render: URL, stored: String, copy: String?, taken: Set<String>,
                         seams: Seams) async throws -> Outcome {
        let kind = ChatMorePicture.sniff(PhoneBackupEngine.head(render).prefix(64))
        var file = render
        var ext = "jpg"
        var made: URL?
        defer { if let made { try? FileManager.default.removeItem(at: made) } }
        if kind != .jpeg {
            if let out = try? seams.tempFile() {
                made = out
                if await convert(render, plan: .heic, to: out, with: seams.converter) {
                    file = out
                } else {
                    ext = PhoneBackupEngine.ownExtension(kind, url: render)
                }
            } else {
                ext = PhoneBackupEngine.ownExtension(kind, url: render)
            }
        }
        var name = PhoneBackupRules.editPath(for: stored, copy: copy, taken: taken)
        if ext != "jpg" { name = String(name.dropLast(3)) + ext }
        return try await post(file, as: name, contentType: ext == "jpg" ? "image/jpeg" : "application/octet-stream",
                              seams: seams)
    }

    /// One conversion, under the app's one-at-a-time gate, off the main
    /// thread at utility priority. False: this phone couldn't.
    static func convert(_ source: URL, plan: PhoneBackupRules.CopyPlan, to dest: URL,
                        with converter: any PhoneBackupConverting) async -> Bool {
        await PhoneBackupGate.conversions.acquire()
        let result: Swift.Result<Void, any Error> = await Task.detached(priority: .utility) {
            Swift.Result { try converter.convert(source, plan: plan, to: dest) }
        }.value
        await PhoneBackupGate.conversions.release()
        if case .failure = result { return false }
        return true
    }

    static func post(_ file: URL, as name: String, contentType: String, seams: Seams) async throws -> Outcome {
        do {
            let answer = try await seams.send(name, file, contentType)
            let reply = try? JSONDecoder().decode(PhoneUploadReply.self, from: answer)
            if let path = reply?.savedPath { return .sent(PhoneBackupRules.lastSegment(path)) }
            if let reply, reply.saved == 0 { return .failed }
            return .sent(name)
        } catch is CancellationError {
            throw CancellationError()
        } catch {
            return .failed
        }
    }
}
