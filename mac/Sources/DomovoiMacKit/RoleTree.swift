import Darwin
import Foundation

/// Gives a folder the role account owns (its HOME, LIMA_HOME, the AI and
/// speech models), and what is in it, to that account, as root, without
/// `chown -R` (security review R7-SUPPLY2-2). The role account can put
/// anything in its own folders, and two things there would make a plain
/// recursive chown hand it files that aren't its own:
/// - a hard link to a root-owned file on the same volume (macOS lets any
///   account make one; chown -R skips symbolic links, not hard links): a
///   file with more than one link is never handed over;
/// - a folder swapped for a symbolic link mid-walk: everything is opened
///   relative to an open folder, O_NOFOLLOW, checked to be what was looked
///   at (device and inode), and changed with fchown on that descriptor.
/// Symbolic links, sockets and anything else that is neither a plain file
/// nor a folder are left as they are; so are other volumes mounted inside.
public enum RoleTree {
    public static let maxDepth = 64

    public struct Report: Equatable {
        /// Folders and files now the account's (that weren't before).
        public var changed = 0
        /// Files left alone because they have more than one link (paths
        /// relative to the top).
        public var hardLinked: [String] = []
        /// Entries that are neither a plain file nor a folder, or changed
        /// while being looked at, or on another volume, or too deep.
        public var skipped: [String] = []
        public init() {}
    }

    /// Gives `path` (a folder whose parent only root can change) and what is
    /// in it to `uid`:`gid`, with `mode` on the folder itself.
    @discardableResult
    public static func give(_ path: String, uid: uid_t, gid: gid_t, mode: mode_t) throws -> Report {
        let url = URL(fileURLWithPath: path)
        let name = url.lastPathComponent
        guard path.hasPrefix("/"), !name.isEmpty, name != "/", name != ".", name != ".." else { throw HelperError("not a folder to give: \(path)") }
        let parent = open(url.deletingLastPathComponent().path, O_RDONLY | O_DIRECTORY | O_CLOEXEC)
        guard parent >= 0 else { throw HelperError("can't open the folder holding \(path): \(String(cString: strerror(errno)))") }
        defer { close(parent) }
        let fd = openat(parent, name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
        guard fd >= 0 else { throw HelperError("\(path) is not a plain folder: \(String(cString: strerror(errno)))") }
        defer { close(fd) }
        var st = stat()
        guard fstat(fd, &st) == 0 else { throw HelperError("can't look at \(path)") }
        var report = Report()
        if st.st_uid != uid || st.st_gid != gid {
            guard fchown(fd, uid, gid) == 0 else { throw HelperError("can't give \(path) to UID \(uid): \(String(cString: strerror(errno)))") }
            report.changed += 1
        }
        guard fchmod(fd, mode) == 0 else { throw HelperError("can't set the mode of \(path): \(String(cString: strerror(errno)))") }
        try walk(fd, device: st.st_dev, rel: "", depth: 1, uid: uid, gid: gid, report: &report)
        return report
    }

    static func walk(_ dfd: Int32, device: dev_t, rel: String, depth: Int, uid: uid_t, gid: gid_t, report: inout Report) throws {
        for name in names(dfd) {
            let r = rel.isEmpty ? name : rel + "/" + name
            var st = stat()
            guard fstatat(dfd, name, &st, AT_SYMLINK_NOFOLLOW) == 0 else { continue }   // gone meanwhile
            let type = st.st_mode & S_IFMT
            guard type == S_IFDIR || type == S_IFREG else { report.skipped.append(r); continue }
            guard st.st_dev == device else { report.skipped.append(r); continue }
            if type == S_IFDIR {
                guard depth < maxDepth else { report.skipped.append(r); continue }
                let fd = openat(dfd, name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
                guard fd >= 0 else { report.skipped.append(r); continue }
                defer { close(fd) }
                var fst = stat()
                guard fstat(fd, &fst) == 0, fst.st_mode & S_IFMT == S_IFDIR, fst.st_dev == st.st_dev, fst.st_ino == st.st_ino else {
                    report.skipped.append(r); continue
                }
                if fst.st_uid != uid || fst.st_gid != gid {
                    guard fchown(fd, uid, gid) == 0 else { throw HelperError("can't give \(r) to UID \(uid): \(String(cString: strerror(errno)))") }
                    report.changed += 1
                }
                try walk(fd, device: device, rel: r, depth: depth + 1, uid: uid, gid: gid, report: &report)
                continue
            }
            if st.st_nlink > 1 { report.hardLinked.append(r); continue }
            // O_NONBLOCK: a FIFO swapped in meanwhile never blocks the open.
            let fd = openat(dfd, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC)
            guard fd >= 0 else { report.skipped.append(r); continue }
            defer { close(fd) }
            var fst = stat()
            guard fstat(fd, &fst) == 0, fst.st_mode & S_IFMT == S_IFREG, fst.st_dev == st.st_dev, fst.st_ino == st.st_ino else {
                report.skipped.append(r); continue
            }
            // Checked again on what is open: a link made since the look.
            if fst.st_nlink > 1 { report.hardLinked.append(r); continue }
            if fst.st_uid != uid || fst.st_gid != gid {
                guard fchown(fd, uid, gid) == 0 else { throw HelperError("can't give \(r) to UID \(uid): \(String(cString: strerror(errno)))") }
                report.changed += 1
            }
        }
    }

    /// Every name in the open folder, or nil when it can't be listed.
    static func namesOrNil(_ fd: Int32) -> [String]? {
        let d = dup(fd)
        guard d >= 0, let dir = fdopendir(d) else { if d >= 0 { close(d) }; return nil }
        closedir(dir)
        return names(fd)
    }

    /// Every name in the open folder (never "." or "..").
    static func names(_ fd: Int32) -> [String] {
        let d = dup(fd)
        guard d >= 0, let dir = fdopendir(d) else { if d >= 0 { close(d) }; return [] }
        defer { closedir(dir) }
        rewinddir(dir)
        var out: [String] = []
        while let e = readdir(dir) {
            let name = withUnsafePointer(to: e.pointee.d_name) { p in
                p.withMemoryRebound(to: CChar.self, capacity: 1024) { String(cString: $0) }
            }
            if name == "." || name == ".." { continue }
            out.append(name)
        }
        return out
    }
}
