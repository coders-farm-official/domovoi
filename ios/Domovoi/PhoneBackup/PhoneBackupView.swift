@preconcurrency import Photos
import DomovoiKit
import SwiftUI
import UniformTypeIdentifiers

/// Phone backup: set it up, see where things go and how much room there
/// is, and watch it run. Opened from Files and from Home's card.
///
/// Before the first backup it shows (160-0005, 160-0023): the house's space
/// and the phone's, what there is to back up, the limit used and left, BOTH
/// destinations (Pictures for photos, Videos for videos), and, plainly, that
/// the household can see what is backed up. "Start backup" turns it on.
struct PhoneBackupView: View {

    let backup: PhoneBackupController

    @Environment(\.dismiss) private var dismiss
    @State private var picking = false
    @State private var folders = PhoneFolderBookmarks()
    @State private var folderTrouble: String?

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    if let gate = backup.localGate {
                        card { line(gate) }
                    } else {
                        stateCard
                        if !backup.choice.confirmed {
                            summaryCard
                        } else {
                            placesCard
                        }
                        choicesCard
                        if !lastSkipped.isEmpty || backup.choice.lastCopyFailures > 0 {
                            skippedCard
                        }
                        notesCard
                    }
                }
                .padding(16)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .navigationTitle(PhoneBackupStrings.title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                }
            }
            .fileImporter(isPresented: $picking, allowedContentTypes: [.folder]) { result in
                guard case .success(let url) = result else { return }
                if folders.add(url) {
                    backup.setFolder(url.standardizedFileURL.path, on: true)
                    folderTrouble = nil
                    Task { await backup.load() }
                } else {
                    folderTrouble = PhoneMediaStrings.folderCouldNotBeKept
                }
            }
        }
        .task { await backup.load() }
    }

    private var lastSkipped: [PhoneBackupSkipped] {
        backup.lastSummary?.skipped ?? backup.choice.lastSkipped
    }

    // MARK: - what is happening

    @ViewBuilder private var stateCard: some View {
        card {
            Text(stateLine)
                .font(.headline)
                .fixedSize(horizontal: false, vertical: true)
            if backup.running, backup.total > 0 {
                ProgressView(value: Double(backup.done), total: Double(max(1, backup.total)))
                    .tint(Color.brandInk)
            }
            if backup.voicePaused {
                line(PhoneBackupStrings.voicePause)
            } else if backup.running, let name = backup.current {
                line(backup.converting ? PhoneBackupStrings.converting(name) : PhoneBackupStrings.sending(name))
            }
            if case .stopped(let detail) = backup.phase {
                // The house's sentence, exactly.
                Text(verbatim: detail)
                    .font(.subheadline)
                    .foregroundStyle(Color.errInk)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let refusal = backup.statusRefusal, !backup.running {
                Text(verbatim: refusal)
                    .font(.subheadline)
                    .foregroundStyle(Color.errInk)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if backup.choice.confirmed {
                FlowRow {
                    if backup.running {
                        Button(PhoneBackupStrings.stop) { backup.stop() }
                            .buttonStyle(.bordered)
                            .frame(minHeight: 44)
                    } else {
                        Button(PhoneBackupStrings.backUpNow) { backup.backUpNow() }
                            .buttonStyle(BrandFillButtonStyle())
                            .disabled(backup.statusRefusal != nil && backup.status == nil)
                    }
                    if backup.choice.enabled {
                        Button(PhoneBackupStrings.turnOff) { backup.turnOff() }
                            .buttonStyle(.borderless)
                            .frame(minHeight: 44)
                    }
                }
            }
        }
    }

    private var stateLine: String {
        switch backup.phase {
        case .checking: return PhoneBackupStrings.checking
        case .reading: return PhoneBackupStrings.reading
        case .running: return PhoneBackupStrings.progress(done: backup.done, total: backup.total)
        case .waiting(let seconds): return PhoneBackupStrings.waiting(seconds: seconds)
        case .finished:
            return backup.lastSummary.map { PhoneBackupStrings.summary(sent: $0.uploaded + $0.copies + $0.edits) }
                ?? PhoneBackupStrings.backedUpNow
        case .paused: return PhoneBackupStrings.pausedUntilHome
        case .stopped: return PhoneBackupStrings.stopped
        case .notAllowed(let why), .failed(let why): return why
        case .idle:
            if let ms = backup.choice.lastFinishedMs {
                return PhoneBackupStrings.lastBackup(fmtRelative(ms))
            }
            return PhoneBackupStrings.neverBackedUp
        }
    }

    private func fmtRelative(_ ms: Int64) -> String {
        Date(timeIntervalSince1970: Double(ms) / 1000).formatted(date: .abbreviated, time: .shortened)
    }

    // MARK: - before the first backup

    @ViewBuilder private var summaryCard: some View {
        card {
            Text(PhoneBackupStrings.householdSees)
                .font(.subheadline.weight(.semibold))
                .fixedSize(horizontal: false, vertical: true)
            destinations
            spaces
            if let plan = backup.plan {
                fact(PhoneBackupStrings.toBackUp, PhoneBackupStrings.toBackUpLine(
                    photos: plan.photos, videos: plan.videos, folderFiles: plan.folderFiles,
                    folderBytes: plan.folderFiles > 0 ? fmtBytes(plan.folderBytes) : nil
                ))
                if plan.photos + plan.videos > 0 { line(PhoneBackupStrings.photoSizeUnknown) }
            }
            Button(PhoneBackupStrings.start) { backup.startFirst() }
                .buttonStyle(BrandFillButtonStyle())
                .disabled(backup.status == nil)
        }
    }

    @ViewBuilder private var placesCard: some View {
        card {
            destinations
            spaces
        }
    }

    @ViewBuilder private var destinations: some View {
        if let status = backup.status {
            fact(PhoneBackupStrings.photosGoTo, status.housePath)
            if let videos = status.videosHousePath {
                fact(PhoneBackupStrings.videosGoTo, videos)
            } else {
                line(PhoneBackupStrings.noVideosFolder)
            }
        }
    }

    @ViewBuilder private var spaces: some View {
        if let status = backup.status {
            if let disk = status.houseDisk {
                fact(PhoneBackupStrings.houseSpace, fmtBytes(disk.availableBytes))
            }
            if let videos = status.videosDisk, videos != status.houseDisk {
                fact(PhoneBackupStrings.videosSpace, fmtBytes(videos.availableBytes))
            }
        }
        if let free = backup.phoneFreeBytes {
            fact(PhoneBackupStrings.phoneSpace, fmtBytes(free))
        }
        if let status = backup.status {
            fact(PhoneBackupStrings.limit, PhoneBackupStrings.limitLine(
                used: fmtBytes(status.usedBytes), limit: fmtBytes(status.limitBytes), left: fmtBytes(status.left)
            ))
            line(PhoneBackupStrings.limitIncludes)
        }
    }

    // MARK: - what to back up

    @ViewBuilder private var choicesCard: some View {
        card {
            Text(PhoneBackupStrings.whatToBackUp)
                .font(.headline)
                .accessibilityAddTraits(.isHeader)
            Toggle(isOn: Binding(get: { backup.choice.photos }, set: { backup.setPhotos($0) })) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(PhoneBackupStrings.photosLibrary)
                    Text(PhoneBackupStrings.photosLibraryLine)
                        .font(.footnote)
                        .foregroundStyle(Color.fgMuted)
                }
            }
            .tint(Color.brandInk)
            if backup.choice.photos {
                switch backup.photosAccess {
                case .notDetermined:
                    line(PhoneBackupStrings.allowPhotos)
                    Button(PhoneBackupStrings.allowAccess) { Task { await backup.askForPhotos() } }
                        .buttonStyle(.bordered)
                        .frame(minHeight: 44)
                case .limited:
                    line(PhoneBackupStrings.limitedPhotos)
                case .denied, .restricted:
                    line(PhoneBackupStrings.deniedPhotos)
                default:
                    EmptyView()
                }
            }
            Divider()
            Text(PhoneBackupStrings.folders)
                .font(.subheadline.weight(.semibold))
            if folders.folders.isEmpty {
                line(PhoneBackupStrings.noFolders)
            }
            ForEach(folders.folders) { folder in
                Toggle(isOn: Binding(
                    get: { backup.choice.folders.contains(folder.path) },
                    set: { backup.setFolder(folder.path, on: $0) }
                )) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(verbatim: folder.name)
                        if folders.unresolvable.contains(folder.path) {
                            Text(PhoneBackupStrings.folderUnreadable)
                                .font(.footnote)
                                .foregroundStyle(Color.errInk)
                        }
                    }
                }
                .tint(Color.brandInk)
            }
            HomeLink(PhoneBackupStrings.addFolder) { picking = true }
            if let folderTrouble { line(folderTrouble) }
        }
    }

    // MARK: - afterwards

    @ViewBuilder private var skippedCard: some View {
        card {
            if !lastSkipped.isEmpty {
                Text(PhoneBackupStrings.skippedHeader(lastSkipped.count))
                    .font(.headline)
                    .accessibilityAddTraits(.isHeader)
                ForEach(Array(lastSkipped.prefix(100).enumerated()), id: \.offset) { _, row in
                    VStack(alignment: .leading, spacing: 2) {
                        Text(verbatim: row.path)
                            .font(.subheadline)
                        Text(verbatim: row.detail)
                            .font(.footnote)
                            .foregroundStyle(Color.fgMuted)
                    }
                    .fixedSize(horizontal: false, vertical: true)
                }
            }
            if backup.choice.lastCopyFailures > 0 {
                line(PhoneBackupStrings.copyFailures(backup.choice.lastCopyFailures))
            }
        }
    }

    @ViewBuilder private var notesCard: some View {
        card {
            line(PhoneBackupStrings.whenItRuns)
            line(PhoneBackupStrings.copiesWhileOpen)
            line(PhoneBackupStrings.deletingKeeps)
        }
    }

    // MARK: - pieces

    private func card<C: View>(@ViewBuilder _ content: () -> C) -> some View {
        VStack(alignment: .leading, spacing: 10) { content() }
            .padding(16)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(.quaternary.opacity(0.4), in: RoundedRectangle(cornerRadius: 16, style: .continuous))
    }

    private func line(_ text: String) -> some View {
        Text(verbatim: text)
            .font(.footnote)
            .foregroundStyle(Color.fgMuted)
            .fixedSize(horizontal: false, vertical: true)
    }

    private func fact(_ label: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(label)
                .font(.footnote)
                .foregroundStyle(Color.fgMuted)
            Text(verbatim: value)
                .font(.subheadline)
        }
        .fixedSize(horizontal: false, vertical: true)
        .accessibilityElement(children: .combine)
    }
}

/// Home's card: only on a phone that may back up (a person's own, paired,
/// not a shared screen or a room).
struct PhoneBackupCard: View {

    @Environment(PhoneBackupController.self) private var backup: PhoneBackupController?
    @State private var open = false

    var body: some View {
        if let backup, backup.cardShown {
            HomeCard(
                title: PhoneBackupStrings.title,
                actionLabel: backup.choice.confirmed ? PhoneBackupStrings.open : PhoneBackupStrings.setUp,
                onAction: { open = true }
            ) {
                Text(verbatim: line(backup))
                    .font(.subheadline)
                    .foregroundStyle(Color.fgMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .sheet(isPresented: $open) { PhoneBackupView(backup: backup) }
        }
    }

    private func line(_ backup: PhoneBackupController) -> String {
        if !backup.choice.confirmed { return PhoneBackupStrings.cardSubtitle }
        if backup.running, backup.total > 0 {
            return PhoneBackupStrings.progress(done: backup.done, total: backup.total)
        }
        switch backup.phase {
        case .paused: return PhoneBackupStrings.pausedUntilHome
        case .stopped(let detail): return detail
        default: break
        }
        if let ms = backup.choice.lastFinishedMs {
            return PhoneBackupStrings.lastBackup(
                Date(timeIntervalSince1970: Double(ms) / 1000).formatted(date: .abbreviated, time: .shortened)
            )
        }
        return PhoneBackupStrings.neverBackedUp
    }
}

/// Files' way in: on any paired phone, so a phone that can't back up hears
/// why (no owner, a shared screen) instead of finding nothing.
struct PhoneBackupFilesEntry: View {

    let paired: Bool

    @Environment(PhoneBackupController.self) private var backup: PhoneBackupController?
    @State private var open = false

    var body: some View {
        if let backup, paired {
            HomeLink(PhoneBackupStrings.filesEntry) { open = true }
                .sheet(isPresented: $open) { PhoneBackupView(backup: backup) }
        }
    }
}
