import Foundation

/// Every sentence phone backup says, in one place.
///
/// The house's own `detail` is shown as written wherever it sends one
/// (§3.13b: "`detail` written to be shown as is"); these are the phone's
/// words around it, and the fallbacks for a refusal that came without one.
public enum PhoneBackupStrings {

    public static let title = "Phone backup"
    public static let cardSubtitle = "Copy this phone's photos and videos to the house."
    public static let filesEntry = "Back up this phone"
    public static let open = "Open"
    public static let setUp = "Set up"

    // MARK: - who may back up

    /// The phone's words for a gate refusal the house sent without a
    /// sentence (the house's own `detail` is used when there is one).
    public static func gate(_ code: String) -> String {
        switch code {
        case "no_owner":
            return "Choose who this phone belongs to first, then back up. It's in Settings → Household → Phones & browsers."
        case "shared_screen":
            return "This device is a shared screen, so it can't back up. Only a person's own phone can."
        case "not_paired", "phones_only":
            return "Pair this phone with the house first. Then it can back up."
        case "not_set_up":
            return "The house isn't set up yet. An admin finishes setup on the dashboard first."
        default:
            return "This phone can't back up to the house."
        }
    }

    public static let roomMode = "A phone in room mode doesn't back up."
    public static let pausedUntilHome = "Paused until home"
    public static let pausedUntilHomeLine =
        "Phone backup works only at home. It starts again when this phone is back on your home Wi-Fi."

    // MARK: - before the first backup

    /// Android's sentence, word for word (`BackupWords.HOUSEHOLD_SEES`).
    public static let householdSees = "Everyone in your household can see these backups, in Files and Photos."
    public static let photosGoTo = "Photos and other files go to"
    public static let videosGoTo = "Videos go to"
    public static let noVideosFolder =
        "The house has no Videos folder right now, so videos aren't backed up. An admin can set one in Settings → Household → Media folders."
    public static let houseSpace = "Space left on the house"
    public static let videosSpace = "Space left for videos"
    public static let phoneSpace = "Space left on this phone"
    public static let limit = "Your backup limit"

    public static func limitLine(used: String, limit: String, left: String) -> String {
        "\(used) of \(limit) used, \(left) left."
    }

    /// Q8 (core-0233) and 160-0025: copies and the latest edit count.
    /// Android's words, with ProRAW, which only an iPhone makes.
    public static let limitIncludes = "Includes JPEG copies of HEIC and ProRAW photos and your latest edits."

    public static let toBackUp = "To back up"

    public static func toBackUpLine(photos: Int, videos: Int, folderFiles: Int, folderBytes: String?) -> String {
        var parts: [String] = []
        if photos > 0 { parts.append(count(photos, "photo")) }
        if videos > 0 { parts.append(count(videos, "video")) }
        if folderFiles > 0 {
            parts.append(folderBytes.map { "\(count(folderFiles, "file")) (\($0)) from folders" }
                ?? "\(count(folderFiles, "file")) from folders")
        }
        return parts.isEmpty ? "Nothing new to back up." : parts.joined(separator: ", ") + "."
    }

    /// PhotoKit doesn't say how big a photo is until it is read. Checked
    /// again (2026-12-08): `PHAssetResource.dataSize` is the first public
    /// byte count, and it is iOS 27 and later (and may be nil even there),
    /// which this app's iOS 26 SDK can't build against; a resource's
    /// `requestData` stream gives a size only by reading every byte (for an
    /// iCloud library, downloading it), and `pixelWidth`/`pixelHeight` say
    /// nothing of bytes. So the wording stays until the SDK is 27.
    public static let photoSizeUnknown =
        "The size of photos and videos is worked out as each one is read, so the total shows as the backup goes."

    public static let start = "Start backup"
    public static let backUpNow = "Back up now"
    public static let stop = "Stop"
    public static let turnOff = "Turn off backup"

    // MARK: - when it runs

    /// §3.13b's sentence, word for word.
    public static let whenItRuns = "Backed up when the phone lets the app run."
    public static let copiesWhileOpen =
        "JPEG copies of HEIC photos, and edits, are made reliably only while the app is open."
    public static let deletingKeeps = "Deleting something on this phone never removes it from the house."

    // MARK: - the privacy card

    /// The Settings privacy card's sentence about phone backup
    /// (``SystemSettingsPrivacy/phoneBackup``): Android's
    /// `PRIVACY_BACKUP_POINT` (`PrivacyCard.kt`), in the iPhone's terms.
    /// What is backed up is the Photos library and the folders you add (not
    /// Android's chosen folders); ProRAW gets a copy too; and there is no
    /// separate permission for a photo's place, which comes with the Photos
    /// access itself (the original goes as PhotoKit writes it, and its copy
    /// keeps the `{GPS}` block, ``PhoneBackupRules/copyProperties(from:quality:)``).
    /// The household and deleting halves are Android's words, and agree with
    /// ``householdSees`` and ``deletingKeeps``.
    public static let privacyPoint =
        "If you turn on Phone backup, the photos and videos in your Photos app, and any folders you add, are "
            + "copied to your Domovoi server, and nowhere else, only on your home Wi-Fi. HEIC and ProRAW photos "
            + "also get a JPEG copy, a photo you edit goes as an \"-edited\" copy, and photos keep the place they "
            + "were taken. Everyone in your household can see the backups. Deleting something on this phone never "
            + "deletes it from the house."

    // MARK: - what to back up

    public static let whatToBackUp = "What to back up"
    public static let photosLibrary = "Photos"
    public static let photosLibraryLine = "Every photo and video in the Photos app."
    public static let allowPhotos = "Allow Domovoi to see your photos to back them up."
    public static let allowAccess = "Allow access"
    public static let limitedPhotos = "Domovoi can see only the photos you chose, so only those are backed up."
    public static let deniedPhotos =
        "Domovoi isn't allowed to see your photos. You can allow it in the Settings app, under Privacy & Security → Photos."
    public static let folders = "Folders"
    public static let addFolder = "Add a folder"
    public static let removeFolder = "Remove"
    public static let folderUnreadable = "This folder can't be opened any more. Add it again."
    public static let noFolders = "No folders yet. Folders you add here are backed up as they are, with their own folders inside."

    // MARK: - while it runs

    public static let checking = "Checking with the house…"
    public static let reading = "Reading what's on this phone…"

    public static func progress(done: Int, total: Int) -> String {
        "Backing up: \(done) of \(total)"
    }

    public static func converting(_ name: String) -> String { "Making a JPEG copy of \(name)" }
    public static func sending(_ name: String) -> String { "Sending \(name)" }

    public static func waiting(seconds: Int64) -> String {
        "The house asked the phone to wait. Trying again in \(max(1, seconds)) s."
    }

    public static let voicePause = "Paused while a voice request is answered."

    // MARK: - afterwards

    public static let backedUpNow = "Backed up just now."
    public static func lastBackup(_ when: String) -> String { "Last backup: \(when)" }
    public static let neverBackedUp = "Not backed up yet."
    public static let stopped = "Stopped"

    public static func skippedHeader(_ n: Int) -> String { "Not backed up (\(n))" }

    /// HEIC-ON-PHONE §2, failure handling.
    public static func copyFailures(_ n: Int) -> String {
        n == 1
            ? "1 photo was backed up without a viewable copy (this phone couldn't convert it)."
            : "\(n) photos were backed up without a viewable copy (this phone couldn't convert them)."
    }

    public static func summary(sent: Int) -> String {
        sent == 0 ? "Everything was already on the house." : "\(count(sent, "file")) sent to the house."
    }

    public static func stoppedFallback(_ code: String) -> String {
        switch code {
        case "limit_reached": return spaceFull
        case "house_full": return "The house ran out of space, so the backup stopped."
        case "no_pictures_folder": return "The house has no Pictures folder right now, so it can't take backups."
        default: return "The backup stopped."
        }
    }

    /// The house's per-person limit, reached on a file (not at the start).
    public static let spaceFull = "Your space on the house is full, so the backup stopped. An admin can change it in Settings → Household → People."

    public static func tooManyFiles(_ limit: Int) -> String {
        "That was \(limit.formatted()) files, the most one backup asks the house about. Back up again to go on."
    }
    public static let badOffset = "The house gave an answer this phone can't use, so this file was left. It's tried again next time."
    public static let notProved =
        "Nothing was backed up: the house hasn't proved that it is the one this phone paired with."
    public static let notPinned =
        "Nothing was backed up: this phone hasn't pinned the house's key yet. Pin it in Settings → Phones & browsers."
    public static let notTheSameHouse =
        "Nothing was backed up: whatever answered isn't the house this phone pinned."
    public static let houseNotUp =
        "Nothing was backed up: the house isn't fully up, so its key can't be checked. It tries again next time."

    public static let skippedFallback = "The house didn't take this file."
    public static let failedFallback = "The backup didn't finish. It tries again next time."
    public static let unreadable = "This file couldn't be read on the phone."
    public static let changedOnTheWay = "This file changed while it was being sent. It's tried again next time."

    static func count(_ n: Int, _ noun: String) -> String {
        "\(n.formatted()) \(noun)\(n == 1 ? "" : "s")"
    }
}
