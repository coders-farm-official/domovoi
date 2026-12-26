import Foundation

/// The one decision the screens share about the device id (``ShellModel/watchedDeviceID``):
/// the id is per house and a fresh start gives a new one, so a model a screen
/// built under one id is dropped and built again under another.
public enum DeviceIDWatch {

    /// Whether models built under `built` are not for `now`. Nothing built yet
    /// and no id yet is no move; no id then an id is one, because what was
    /// built under no id asked as a stranger.
    /// Whether the house moved since the models were built at `built`. A switch
    /// made while a screen is covered by another never reaches the screen's
    /// visible-only watcher, and the shell does not close the screens for a
    /// plain house switch (only for a change of owner, ``ShellModel/rebuildEpoch``),
    /// so the screen asks again when it reappears. Nothing built yet is no move.
    public static func houseMoved(builtAt built: String?, now: String) -> Bool {
        guard let built else { return false }
        return ServerCredentials.normalize(built) != ServerCredentials.normalize(now)
    }

    public static func moved(builtFor built: String?, to now: String?) -> Bool {
        built != now
    }
}
