import Foundation

/// THE plug-in point for the native call library (`native/domovoi-calls`):
/// see `DirectCallMedia.swift`'s header.
///
/// Today no library is linked, so ``available`` is false and ``make()``
/// answers nil. Wiring it in: add the xcframework as a package dependency
/// (as `Vendor/domovoi-tor` is: a release download checked by SHA-256, or a
/// local build through `DOMOVOI_CALLS_XCFRAMEWORK`), implement
/// ``DirectCallMedia`` and ``DirectCallCodec`` over its C API in the
/// `canImport` branch below, and set ``AwayCallGate/phoneCarriesAudio`` to
/// ``available``.
public enum DirectCallNative {

    /// Whether this build links the native call library.
    public static let available = false

    /// A fresh direct link for one call, or nil when this build has none.
    public static func make() -> (any DirectCallMedia)? {
        nil
    }
}
