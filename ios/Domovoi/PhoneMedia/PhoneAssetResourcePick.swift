@preconcurrency import Photos
import DomovoiKit

/// The resource of an asset to send, chosen **by type**
/// (``PhoneBackupRules/pickResource(_:isVideo:version:)``), never
/// `assetResources(for:).first`, whose order PhotoKit does not document
/// (HEIC-ON-PHONE I.7). Synchronous, so no `PHAsset` crosses an `await`.
enum PhoneAssetResourcePick {

    static func kind(_ type: PHAssetResourceType) -> PhoneBackupRules.ResourceKind {
        switch type {
        case .photo: return .photo
        case .video: return .video
        case .fullSizePhoto: return .fullSizePhoto
        case .fullSizeVideo: return .fullSizeVideo
        case .pairedVideo: return .pairedVideo
        case .fullSizePairedVideo: return .fullSizePairedVideo
        case .adjustmentData: return .adjustmentData
        case .adjustmentBasePhoto: return .adjustmentBasePhoto
        case .alternatePhoto: return .alternatePhoto
        case .audio: return .audio
        default: return .other
        }
    }

    /// The asset's resource for `version`: the original as shot (`.photo` /
    /// `.video`), or what the person sees now (`.fullSizePhoto` /
    /// `.fullSizeVideo` when edited).
    static func resource(of asset: PHAsset, version: PhoneBackupRules.AssetVersion) -> PHAssetResource? {
        resource(in: PHAssetResource.assetResources(for: asset), isVideo: asset.mediaType == .video, version: version)
    }

    static func resource(in resources: [PHAssetResource], isVideo: Bool, version: PhoneBackupRules.AssetVersion) -> PHAssetResource? {
        let kinds = resources.map { kind($0.type) }
        guard let index = PhoneBackupRules.pickResource(kinds, isVideo: isVideo, version: version) else { return nil }
        return resources[index]
    }

    /// One resource of exactly this type (the edit recipe, the edit's render).
    static func resource(in resources: [PHAssetResource], type: PHAssetResourceType) -> PHAssetResource? {
        resources.first { $0.type == type }
    }
}
