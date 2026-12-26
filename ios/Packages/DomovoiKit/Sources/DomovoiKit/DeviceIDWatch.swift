import Foundation

/// The one decision the screens share about the device id (``ShellModel/watchedDeviceID``):
/// the id is per house and a fresh start gives a new one, so a model a screen
/// built under one id is dropped and built again under another.
public enum DeviceIDWatch {

    /// Whether models built under `built` are not for `now`. Nothing built yet
    /// and no id yet is no move; no id then an id is one, because what was
    /// built under no id asked as a stranger.
    public static func moved(builtFor built: String?, to now: String?) -> Bool {
        built != now
    }
}
