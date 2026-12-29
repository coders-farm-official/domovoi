import DomovoiKit
import SwiftUI
import UIKit

/// Decoded thumbnails, so a redraw doesn't decode a tile's bytes again.
/// Bounded explicitly, as ``PhotoThumbStore`` is: at most ``countLimit``
/// pictures and ``costLimit`` bytes of decoded pixels, and the system may
/// drop them sooner under memory pressure (`NSCache`).
@MainActor
enum PhotoImageCache {
    static let countLimit = 300
    static let costLimit = 64 * 1024 * 1024

    private static let cache: NSCache<NSString, UIImage> = {
        let c = NSCache<NSString, UIImage>()
        c.countLimit = countLimit
        c.totalCostLimit = costLimit
        return c
    }()

    /// The picture for `path`'s `data`, decoded once.
    static func image(_ path: String, _ data: Data) -> UIImage? {
        let key = "\(path)#\(data.count)" as NSString
        if let held = cache.object(forKey: key) { return held }
        guard let made = UIImage(data: data) else { return nil }
        let cost = Int(made.size.width * made.scale * made.size.height * made.scale * 4)
        cache.setObject(made, forKey: key, cost: cost)
        return made
    }
}

/// Decoded face crops, apart from the photos' (``PhotoImageCache``) so they
/// can be let go on their own: ``PhotoThumbStore/dropFaces()`` and a change
/// of house call ``clear()`` (through ``PhotoThumbStore/onFacesDropped``), and
/// the cache is also bounded (a few hundred small pictures). A face is
/// personal data: nothing of it is kept on disk, and nothing in memory
/// outlives the drop.
@MainActor
enum PhotoFaceImageCache {
    private static let cache: NSCache<NSString, UIImage> = {
        let c = NSCache<NSString, UIImage>()
        c.countLimit = 200
        c.totalCostLimit = 8 * 1024 * 1024
        return c
    }()

    static func image(_ path: String, _ data: Data) -> UIImage? {
        let key = "\(path)#\(data.count)" as NSString
        if let held = cache.object(forKey: key) { return held }
        guard let made = UIImage(data: data) else { return nil }
        cache.setObject(made, forKey: key, cost: Int(made.size.width * made.scale * made.size.height * made.scale * 4))
        return made
    }

    static func clear() { cache.removeAllObjects() }
}

/// One thumbnail (a photo's at `size`, a video's poster), asked for when it
/// is laid out (a lazy grid lays out only what is near the screen). A
/// thumbnail the house hasn't made yet shows a quiet placeholder until the
/// thumbnail worker's push says it is saved (``PhotoThumbStore``).
struct PhotoThumbView: View {
    let libraryID: String
    let path: String
    let video: Bool
    var size = "m"
    var fit = false
    let thumbs: PhotoThumbStore
    /// Said when the picture's bytes are held but do not decode.
    var onUndecodable: (() -> Void)?

    private var thumbPath: String {
        PhotosRules.thumbPath(libraryID: libraryID, path: path, video: video, size: size)
    }

    var body: some View {
        ZStack {
            Color(.secondarySystemBackground)
            switch thumbs.thumb(thumbPath) {
            case .image(let data):
                if let picture = PhotoImageCache.image(thumbPath, data) {
                    if fit {
                        Image(uiImage: picture).resizable().scaledToFit()
                    } else {
                        Image(uiImage: picture).resizable().scaledToFill()
                    }
                } else {
                    placeholder.task { onUndecodable?() }
                }
            case .waiting, .failed:
                placeholder
            case .loading, nil:
                EmptyView()
            }
        }
        .clipped()
        .onAppear {
            thumbs.want(thumbPath, ident: PhotosRules.thumbIdent(libraryID: libraryID, path: path, video: video, size: size))
        }
        .accessibilityHidden(true)
    }

    private var placeholder: some View {
        Image(systemName: video ? "film" : "photo")
            .font(.title3)
            .foregroundStyle(Color.fgMuted.opacity(0.6))
    }
}

/// One tile of a grid: the picture and its date, nothing more (owner,
/// 2026-12-06: no "Might show" guess and no "not looked at yet" line on a
/// tile; the description and its disclaimer are in the details). Its label
/// is the file's name, never a caption. A tap opens a photo's details; a long
/// press opens them too, as on the dashboard.
///
/// Photos lists photos only. A video tile (its play badge and Info button)
/// is drawn only on a person's page, which still lists their videos.
struct PhotoTileView: View {
    let item: PhotoItem
    let thumbs: PhotoThumbStore
    let onOpen: (PhotoItem) -> Void
    let onInfo: (PhotoItem) -> Void
    /// Select mode (add to album, remove from album): a tap picks the tile.
    var selecting = false
    var selected = false
    /// The date under the picture (off where a row's heading already says
    /// when, as "On this day" does).
    var showsDate = true

    private var verb: String {
        if selecting { return selected ? "unselect" : "select" }
        return item.video ? "play" : "open"
    }

    var body: some View {
        Button { onOpen(item) } label: {
            VStack(alignment: .leading, spacing: 2) {
                Color.clear
                    .aspectRatio(1, contentMode: .fit)
                    .overlay { PhotoThumbView(libraryID: item.libraryID, path: item.path, video: item.video, thumbs: thumbs) }
                    .overlay(alignment: .bottomLeading) { badge }
                    .overlay(alignment: .topLeading) { picked }
                    .clipShape(RoundedRectangle(cornerRadius: 6))
                    .overlay {
                        if selected { RoundedRectangle(cornerRadius: 6).strokeBorder(Color.brand, lineWidth: 3) }
                    }
                if showsDate {
                    // Always a line, so the grid's rows stay even.
                    Text(verbatim: PhotosRules.tileDate(item) ?? " ")
                        .font(.caption2)
                        .foregroundStyle(Color.fgMuted)
                        .lineLimit(1)
                }
            }
            .contentShape(.rect)
        }
        .buttonStyle(.plain)
        .overlay(alignment: .topTrailing) {
            if item.video && !selecting {
                Button { onInfo(item) } label: {
                    Image(systemName: "info.circle.fill")
                        .symbolRenderingMode(.palette)
                        .foregroundStyle(.white, .black.opacity(0.45))
                        .font(.body)
                        .frame(width: 44, height: 44)
                        .contentShape(.rect)
                }
                .buttonStyle(.plain)
                .accessibilityLabel(Text(verbatim: "info about \(item.name)"))
            }
        }
        .contextMenu {
            Button { onInfo(item) } label: { Label("info", systemImage: "info.circle") }
        }
        .accessibilityLabel(Text(verbatim: "\(verb) \(item.name)" + (item.friendMark.map { ", \($0)" } ?? "")))
        .accessibilityAddTraits(selecting && selected ? .isSelected : [])
        .accessibilityAction(named: Text("info")) { onInfo(item) }
    }

    @ViewBuilder private var picked: some View {
        if selecting {
            Image(systemName: selected ? "checkmark.circle.fill" : "circle")
                .font(.title3)
                .foregroundStyle(.white)
                .background(Circle().fill(.black.opacity(0.35)))
                .padding(4)
        }
    }

    @ViewBuilder private var badge: some View {
        if let mark = item.friendMark {
            // The friend mark, the same words as a Files row ("From ...").
            Image(systemName: "person.2.fill")
                .font(.caption2)
                .foregroundStyle(.white)
                .padding(.horizontal, 4)
                .padding(.vertical, 2)
                .background(.black.opacity(0.55), in: RoundedRectangle(cornerRadius: 4))
                .padding(4)
                .accessibilityLabel(Text(verbatim: mark))
                .accessibilityIdentifier("photos.received.mark")
        } else if item.video {
            HStack(spacing: 2) {
                Image(systemName: "play.fill").font(.caption2)
                if let at = item.atS { Text(verbatim: fmtDur(at)).font(.caption2) }
            }
            .foregroundStyle(.white)
            .padding(.horizontal, 4)
            .padding(.vertical, 1)
            .background(.black.opacity(0.55), in: RoundedRectangle(cornerRadius: 4))
            .padding(4)
        }
    }
}

/// One face, as the server cuts it (`GET /api/faces/face/{id}/thumb`): the
/// phone does no cropping of its own. A face in a video shows the video's
/// poster (no frame to cut from). A crop the server hasn't made yet
/// (`204`) is a quiet circle until `media_thumbs.ready` names it. Nil: an
/// empty circle while the face is read. Crops are held in memory only (the
/// bytes in ``PhotoThumbStore``, the decoded pictures in
/// ``PhotoFaceImageCache``) and dropped together on a forget, on leaving
/// Photos or a person's or group's page, on a change of who is asking
/// (an admin sign-out included) and on a change of house.
struct PhotoFaceView: View {
    let face: FaceRow?
    let size: CGFloat
    let thumbs: PhotoThumbStore

    var body: some View {
        ZStack(alignment: .topLeading) {
            Color(.secondarySystemBackground)
            if let face {
                if face.kind == "video" {
                    PhotoThumbView(libraryID: face.libraryID, path: face.relPath, video: true, thumbs: thumbs,
                                   onUndecodable: { thumbs.markUndrawable(face) })
                        .frame(width: size, height: size)
                } else {
                    switch thumbs.faceCrops {
                    case .server:
                        if PhotosRules.hasServerCrop(face) {
                            PhotoFaceCropView(faceID: face.faceID, thumbs: thumbs)
                                .frame(width: size, height: size)
                        }
                    case .local:
                        PhotoFaceLocalCropView(face: face, size: size, thumbs: thumbs)
                    case .unknown:
                        // Not yet known how this house gives faces: an empty
                        // circle, nothing asked for.
                        EmptyView()
                    }
                }
            }
        }
        .frame(width: size, height: size)
        .clipShape(Circle())
        .task { thumbs.settleFaceCrops() }
        .accessibilityLabel(Text("a face"))
    }
}

/// One face at a house with no face-crop route (1.5.0 to 1.6.1): cut here
/// from its photo's thumbnail by its box with a margin round it
/// (``PhotosRules/faceCrop(_:)``), as before the server cut them. Held like
/// a server crop: in memory only (the bytes in ``PhotoThumbStore``, marked as
/// a face's, the decoded picture in ``PhotoFaceImageCache``), dropped
/// together on a forget, on leaving Photos or a person's or group's page, on
/// a change of who is asking and on a change of house.
struct PhotoFaceLocalCropView: View {
    let face: FaceRow
    let size: CGFloat
    let thumbs: PhotoThumbStore

    private var path: String {
        PhotosRules.thumbPath(libraryID: face.libraryID, path: face.relPath, video: false, size: "l")
    }

    var body: some View {
        let crop = PhotosRules.faceCrop(face.box)
        ZStack {
            Color(.secondarySystemBackground)
            switch thumbs.thumb(path) {
            case .image(let data):
                if let picture = PhotoFaceImageCache.image(path, data) {
                    Image(uiImage: picture)
                        .resizable()
                        .scaledToFill()
                        .frame(width: size * crop.scaleX, height: size * crop.scaleY)
                        .offset(x: -crop.offsetX * size, y: -crop.offsetY * size)
                        .frame(width: size, height: size, alignment: .topLeading)
                } else {
                    placeholder.task { thumbs.markUndrawable(path: path) }
                }
            case .waiting, .failed:
                placeholder
            case .loading, nil:
                EmptyView()
            }
        }
        .frame(width: size, height: size)
        .clipped()
        .task(id: thumbs.faceEpoch) {
            thumbs.onFacesDropped = { PhotoFaceImageCache.clear() }
            thumbs.wantFace(face)
        }
        .accessibilityHidden(true)
    }

    private var placeholder: some View {
        Image(systemName: "person.crop.circle")
            .font(.title3)
            .foregroundStyle(Color.fgMuted.opacity(0.6))
    }
}

/// The server's crop of one face, asked for when it is laid out.
struct PhotoFaceCropView: View {
    let faceID: Int64
    let thumbs: PhotoThumbStore

    private var path: String { PhotosRules.faceThumbPath(faceID) }

    var body: some View {
        ZStack {
            Color(.secondarySystemBackground)
            switch thumbs.thumb(path) {
            case .image(let data):
                if let picture = PhotoFaceImageCache.image(path, data) {
                    Image(uiImage: picture).resizable().scaledToFill()
                } else {
                    // Bytes that do not decode are not a drawn face.
                    placeholder.task { thumbs.markUndrawable(path: path) }
                }
            case .waiting, .failed:
                placeholder
            case .loading, nil:
                EmptyView()
            }
        }
        .clipped()
        // On appearing, and again whenever the crops were dropped
        // (``PhotoThumbStore/faceEpoch``): SwiftUI doesn't order the old
        // page's `onDisappear` (which drops) before the new page's
        // appearance, so a crop asked for just before a drop is asked for
        // again here, not left blank.
        .task(id: thumbs.faceEpoch) {
            // The decoded copies go with the bytes (once, wherever it is asked).
            thumbs.onFacesDropped = { PhotoFaceImageCache.clear() }
            thumbs.want(path, ident: PhotosRules.faceThumbIdent(faceID))
        }
        .accessibilityHidden(true)
    }

    private var placeholder: some View {
        Image(systemName: "person.crop.circle")
            .font(.title3)
            .foregroundStyle(Color.fgMuted.opacity(0.6))
    }
}

/// The grids' columns: as many 104-point tiles as fit.
let photoGridColumns = [GridItem(.adaptive(minimum: 104), spacing: 4)]

/// A muted line of plain text (a model's or the house's words: never
/// Markdown).
struct PhotoMuted: View {
    let text: String
    init(_ text: String) { self.text = text }
    var body: some View {
        Text(verbatim: text)
            .font(.footnote)
            .foregroundStyle(Color.fgMuted)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// A heading, as a header to VoiceOver.
struct PhotoHeading: View {
    let text: String
    var sub: String?
    init(_ text: String, sub: String? = nil) { self.text = text; self.sub = sub }
    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(verbatim: text)
                .font(.headline)
                .accessibilityAddTraits(.isHeader)
            if let sub { PhotoMuted(sub) }
        }
        .padding(.top, 6)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// Why a list is empty: a title and its line.
struct PhotoEmpty: View {
    let title: String
    let line: String
    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(verbatim: title).font(.subheadline.weight(.semibold))
            PhotoMuted(line)
        }
        .padding(.vertical, 12)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// A paged list's foot: loading, the failure with a way to try again, or
/// nothing.
struct PhotoPagedFoot<Row: PagedRow>: View {
    let state: PagedState<Row>
    let retry: () -> Void

    var body: some View {
        if state.loading {
            ProgressView().frame(maxWidth: .infinity)
        } else if let error = state.error {
            VStack(alignment: .leading, spacing: 6) {
                Text(verbatim: error)
                    .font(.footnote)
                    .foregroundStyle(Color.errInk)
                    .fixedSize(horizontal: false, vertical: true)
                HomeLink("try again", action: retry)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

/// The back row of a page inside a tab.
struct PhotoBackRow: View {
    let label: String
    let onBack: () -> Void
    var body: some View {
        Button(action: onBack) {
            HStack(spacing: 6) {
                Image(systemName: "chevron.left")
                Text(verbatim: label).lineLimit(1)
            }
            .font(.subheadline.weight(.semibold))
            .frame(minHeight: 44)
            .contentShape(.rect)
        }
        .buttonStyle(.plain)
        .foregroundStyle(Color.brandInk)
        .accessibilityLabel(Text(verbatim: "back: \(label)"))
    }
}
