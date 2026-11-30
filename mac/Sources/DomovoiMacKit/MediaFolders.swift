import Darwin
import Darwin.membership
import Foundation

/// The media folders as the root helper sees them (security review
/// R7-SUPPLY2-1). The media root and its kind folders are the household's:
/// another account on this Mac may be able to rename what is in them. Root
/// puts the role account's inherited access entry on them on every install
/// and repair, and Lima shares them into the VM writable, so a folder
/// swapped for a link would hand the role account (and the VM) write access
/// to wherever the link points. So, the Mac twin of the Windows host's
/// MediaFolders.RootProblem / StoredProblem / LinkIn:
/// - the path alone (`pathProblem`, system install): never a system folder
///   or inside one (/System, /Library, /Applications, /private, ...),
///   never /, /Users, /Users/Shared, /Volumes or an account's home itself;
///   compared without case (APFS);
/// - on disk (`open`): the root is walked from the layout's root one
///   component at a time, each opened O_NOFOLLOW|O_DIRECTORY, so no part of
///   it may be a link (what is checked is what is opened, and no link means
///   the resolved path is the written one); a root inside /Users/NAME must
///   be in the home of the account that ran Setup (or, on a repair, of the
///   account that owns the root); each kind folder is opened the same way
///   below the root's descriptor and must belong to root, the account that
///   ran Setup or the root's owner;
/// - system install, on the open descriptors (security review delta,
///   item 1: Lima resolves each mount's path again at every VM start, so
///   nothing on the way may be another account's to change): the root must
///   belong to root or the trusted account (the one that ran Setup; on a
///   repair the one recorded then) and not be writable by group or others;
///   each folder above it must belong to root or that account and not be
///   writable by group or others, or be sticky with the next name owned by
///   root or that account (/Users/Shared); a volume that ignores ownership
///   is refused (anyone can change anything on it); and no access-list
///   entry on the root or a folder above it may let anyone else add,
///   remove or rename a name in it, or change its access list (R7F-HOSTS-3:
///   macOS decides a rename from the list as well as the mode), except the
///   role account's own entry on the root;
/// - what root then changes (owner, mode, the access entry) is changed on
///   the open descriptors, never by path, and Lima's mounts are rendered
///   only from folders that passed.
public enum MediaGuard {
    /// Top-level folders the media root may not be in (below the layout's
    /// root, `/` in the real install).
    static let systemTrees = ["system", "library", "applications", "private", "usr", "bin", "sbin", "var", "etc", "tmp", "opt", "cores", "dev"]
    /// Folders the media root may be inside of, but not be.
    static let notItself: [[String]] = [[], ["users"], ["users", "shared"], ["volumes"]]

    /// The root's components below the layout's root (lexical: `..` is
    /// folded first), or nil when it isn't below it.
    static func relative(_ root: String, layout: Layout) -> [String]? {
        guard root.hasPrefix("/") else { return nil }
        let std = URL(fileURLWithPath: root).standardized.path
        let base = layout.root.path
        let rest: Substring
        if base == "/" { rest = Substring(std) } else if std == base { rest = "" } else if std.hasPrefix(base + "/") {
            rest = std.dropFirst(base.count)
        } else { return nil }
        return rest.split(separator: "/").map(String.init)
    }

    /// Why `root` can't be the system install's media root, from its path
    /// alone, or nil.
    public static func pathProblem(_ root: String, layout: Layout) -> String? {
        guard root.hasPrefix("/") else { return "the media folder must be an absolute path" }
        let std = URL(fileURLWithPath: root).standardized.path
        guard let rel = relative(root, layout: layout) else { return "\(std) is not inside \(layout.root.path)" }
        let lower = rel.map { $0.lowercased() }
        if notItself.contains(lower) { return "\(std) can't be the media folder: choose a folder inside it" }
        if let first = lower.first, systemTrees.contains(first) {
            return "\(std) can't be the media folder: it is (or is inside) a folder of macOS or of the programs; choose one in /Users/Shared, in your home folder or on another drive"
        }
        if lower.count == 2, lower[0] == "users" { return "\(std) is an account's home folder: choose a folder inside it" }
        return nil
    }

    /// One media folder, open.
    public struct Folder {
        public let fd: Int32
        public let path: String
        /// Made by this call.
        public let made: Bool
        /// The kind folder's mount (nil for the root).
        public let mount: MediaMount?
    }

    /// The root and its kind folders, open; closed with it.
    public final class Opened {
        public let root: Folder
        public let kinds: [Folder]
        init(root: Folder, kinds: [Folder]) {
            self.root = root
            self.kinds = kinds
        }
        deinit { ([root] + kinds).forEach { close($0.fd) } }
        public var all: [Folder] { [root] + kinds }
        /// Lima's mounts: only folders that passed.
        public var mounts: [MediaMount] { kinds.compactMap(\.mount) }
    }

    /// Opens the media root and its kind folders with no link anywhere on
    /// the way (see above). `make`: called with each missing folder's path
    /// (and whether it is the root or a kind folder, not a parent) once this
    /// call has made it with mkdirat below its parent's descriptor, 0755
    /// (the umask applies); nil: a missing folder is an error.
    /// `closeRoot`: the root is one an earlier Setup made: a group- or
    /// world-writable mode on it (an older Setup's 0775) is closed as soon
    /// as it is open, before anything else is checked (`log` says so).
    /// `roleUID`: the role account, whose own access entry the root may carry.
    public static func open(root: String, kinds: [MediaMount], layout: Layout, setupUID: uid_t?, roleUID: uid_t? = nil,
                            closeRoot: Bool = false, log: (String) -> Void = { _ in },
                            make: ((_ path: String, _ isMedia: Bool) throws -> Void)?) throws -> Opened {
        if layout.mode == .system, let why = pathProblem(root, layout: layout) { throw HelperError(why) }
        guard let rel = relative(root, layout: layout) else { throw HelperError("\(root) is not inside \(layout.root.path)") }
        let lower = rel.map { $0.lowercased() }
        // The layout's root is trusted (/ in the real install; a test's or
        // the user mode's prefix, which may itself sit behind /var).
        var cur = Darwin.open(layout.root.path, O_RDONLY | O_DIRECTORY | O_CLOEXEC)
        guard cur >= 0 else { throw HelperError("can't open \(layout.root.path): \(String(cString: strerror(errno)))") }
        var path = layout.root.path == "/" ? "" : layout.root.path
        var homeOwner: uid_t?
        var rootMade = false
        // The folders on the way, for the system install's rules below.
        var above: [Above] = []
        for (i, c) in rel.enumerated() {
            guard c != ".", c != ".." else { close(cur); throw HelperError("\(root): no . or .. in the media folder's path") }
            var dst = stat()
            guard fstat(cur, &dst) == 0 else { close(cur); throw HelperError("can't look at \(path.isEmpty ? "/" : path)") }
            // Its access list is read while it is open (R7F-HOSTS-3).
            above.append(Above(path: path.isEmpty ? "/" : path, st: dst, writers: layout.mode == .system ? aclWriters(fd: cur) : []))
            path += "/" + c
            let last = i == rel.count - 1
            let next: (fd: Int32, made: Bool)
            do { next = try step(cur, c, path, isMedia: last, make: make) } catch { close(cur); throw error }
            close(cur)
            cur = next.fd
            if last { rootMade = next.made }
            if i == 1, lower[0] == "users", lower[1] != "shared" {
                var st = stat()
                guard fstat(cur, &st) == 0 else { close(cur); throw HelperError("can't look at \(path)") }
                homeOwner = st.st_uid
            }
        }
        var rst = stat()
        guard fstat(cur, &rst) == 0 else { close(cur); throw HelperError("can't look at \(root)") }
        // An earlier Setup's root: closed first (delta item 4), so a kind
        // folder refused below doesn't leave it open to other accounts.
        if closeRoot, layout.mode == .system, rst.st_mode & 0o022 != 0 {
            if fchmod(cur, rst.st_mode & 0o7755) == 0 {
                log("the media folder \(path) is no longer writable by the Mac's other accounts (its kind folders still are)")
                rst.st_mode &= 0o7755
            } else {
                log("note: the media folder \(path) couldn't be closed to the Mac's other accounts: \(String(cString: strerror(errno)))")
            }
        }
        if let home = homeOwner {
            let who = setupUID ?? rst.st_uid
            guard home == who else {
                close(cur)
                throw HelperError("\(root) is inside another account's home folder: Domovoi won't share it (choose a folder in /Users/Shared or in your own home folder)")
            }
        }
        if layout.mode == .system {
            let trusted = setupUID ?? rst.st_uid
            if let why = ownershipProblem(root: path, rootStat: rst, above: above, trusted: trusted, rootFD: cur,
                                          rootWriters: aclWriters(fd: cur), roleUID: roleUID) {
                close(cur)
                throw HelperError(why)
            }
        }
        let rootFolder = Folder(fd: cur, path: path.isEmpty ? "/" : path, made: rootMade, mount: nil)
        var kindFolders: [Folder] = []
        func fail(_ e: Error) -> Error {
            close(cur)
            kindFolders.forEach { close($0.fd) }
            return e
        }
        let allowed: Set<uid_t> = Set([0, rst.st_uid] + (setupUID.map { [$0] } ?? []))
        for m in kinds {
            guard MediaMount.validName(m.name) else { throw fail(HelperError("media folder name \(m.name) must be letters, digits, - or _")) }
            let kpath = rootFolder.path + "/" + m.name
            let k: (fd: Int32, made: Bool)
            do { k = try step(cur, m.name, kpath, isMedia: true, make: make) } catch { throw fail(error) }
            var st = stat()
            guard fstat(k.fd, &st) == 0 else { close(k.fd); throw fail(HelperError("can't look at \(kpath)")) }
            guard allowed.contains(st.st_uid) else {
                close(k.fd)
                throw fail(HelperError("\(kpath) belongs to another account (UID \(st.st_uid)), not to the media folder's owner: Domovoi won't share it. Move it out of the way, or give it to the media folder's owner, then run Setup's repair."))
            }
            kindFolders.append(Folder(fd: k.fd, path: kpath, made: k.made, mount: MediaMount(name: m.name, hostPath: kpath)))
        }
        return Opened(root: rootFolder, kinds: kindFolders)
    }

    /// A folder recorded earlier (the uninstall's media folders), opened
    /// from the layout's root with no link anywhere on the way, and no other
    /// rule; nil when it is gone or something on the way is a link or not a
    /// folder (R7-HOSTKIT-6).
    public static func openPlain(_ path: String, layout: Layout) -> Int32? {
        guard let rel = relative(path, layout: layout) else { return nil }
        var cur = Darwin.open(layout.root.path, O_RDONLY | O_DIRECTORY | O_CLOEXEC)
        guard cur >= 0 else { return nil }
        for c in rel {
            guard c != ".", c != ".." else { close(cur); return nil }
            let next = openat(cur, c, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
            close(cur)
            guard next >= 0 else { return nil }
            cur = next
        }
        return cur
    }

    /// A folder on the way to the root, as the walk saw it while it was open.
    struct Above {
        let path: String
        let st: stat
        /// Its access list's writers (aclWriters).
        let writers: [ACLWriter]
    }

    /// One access-list entry that lets someone add, remove or rename a name
    /// in a folder, or change its access list: `uid` for an account, nil for
    /// a group, an unknown entry or a list that can't be read.
    struct ACLWriter: Equatable {
        let uid: uid_t?
        let who: String
    }

    /// The permissions that let an entry's holder change what a folder holds
    /// (add, remove or rename a name), or the folder's access list or owner.
    static let writePerms: [acl_perm_t] = [ACL_ADD_FILE, ACL_ADD_SUBDIRECTORY, ACL_DELETE_CHILD, ACL_WRITE_SECURITY, ACL_CHANGE_OWNER]

    /// The allow entries on the open folder `fd` (its own and inherited)
    /// with a permission in `writePerms`. No list: none. A list that can't
    /// be read counts as one unknown writer.
    static func aclWriters(fd: Int32) -> [ACLWriter] {
        guard let acl = acl_get_fd_np(fd, ACL_TYPE_EXTENDED) else {
            if errno == ENOENT || errno == ENOTSUP || errno == EOPNOTSUPP { return [] }
            return [ACLWriter(uid: nil, who: "an access list that can't be read (\(String(cString: strerror(errno))))")]
        }
        defer { acl_free(UnsafeMutableRawPointer(acl)) }
        var out: [ACLWriter] = []
        var entry: acl_entry_t?
        var which = ACL_FIRST_ENTRY.rawValue
        while acl_get_entry(acl, which, &entry) == 0, let e = entry {
            which = ACL_NEXT_ENTRY.rawValue
            var tag = acl_tag_t(0)
            guard acl_get_tag_type(e, &tag) == 0, tag == ACL_EXTENDED_ALLOW else { continue }
            var permset: acl_permset_t?
            guard acl_get_permset(e, &permset) == 0, let ps = permset,
                  writePerms.contains(where: { acl_get_perm_np(ps, $0) == 1 }) else { continue }
            guard let q = acl_get_qualifier(e) else { out.append(ACLWriter(uid: nil, who: "an entry for no one known")); continue }
            var id = id_t(0)
            var type: Int32 = 0
            let r = mbr_uuid_to_id(q.assumingMemoryBound(to: UInt8.self), &id, &type)
            acl_free(q)
            if r != 0 { out.append(ACLWriter(uid: nil, who: "an entry for an unknown account")) }
            else if type == ID_TYPE_UID { out.append(ACLWriter(uid: uid_t(id), who: "UID \(id)")) }
            else { out.append(ACLWriter(uid: nil, who: "group \(id)")) }
        }
        return out
    }

    /// Why the root, or a folder above it, could be changed by an account
    /// other than root and `trusted` (see the type's comment), or nil.
    static func ownershipProblem(root: String, rootStat rst: stat, above: [Above], trusted: uid_t, rootFD: Int32,
                                 rootWriters: [ACLWriter] = [], roleUID: uid_t? = nil) -> String? {
        let ok: Set<uid_t> = [0, trusted]
        func stranger(_ w: [ACLWriter], allowing: Set<uid_t>) -> ACLWriter? {
            w.first { $0.uid.map { !allowing.contains($0) } ?? true }
        }
        var fs = statfs()
        if fstatfs(rootFD, &fs) == 0, fs.f_flags & UInt32(MNT_IGNORE_OWNERSHIP) != 0 {
            return "\(root) is on a drive that ignores ownership, where any account on this Mac can change anything: Domovoi won't share it. Turn off \"Ignore ownership on this volume\" in the drive's Get Info window, or choose another folder."
        }
        guard ok.contains(rst.st_uid) else {
            return "\(root) belongs to another account (UID \(rst.st_uid)), not to root or the account that ran Setup (UID \(trusted)): Domovoi won't share it. Choose a folder of your own."
        }
        guard rst.st_mode & 0o022 == 0 else {
            return "\(root) can be changed by the Mac's other accounts (mode \(String(rst.st_mode & 0o7777, radix: 8))): Domovoi won't share it until only its owner can (chmod go-w \"\(root)\")."
        }
        if let w = stranger(rootWriters, allowing: ok.union(roleUID.map { [$0] } ?? [])) {
            return "\(root) has an access entry that lets \(w.who) change what is in it: Domovoi won't share it until only its owner can. Remove that entry in the folder's Get Info window (Sharing & Permissions), or with chmod -N \"\(root)\"."
        }
        for (i, a) in above.enumerated() {
            if let w = stranger(a.writers, allowing: ok) {
                return "\(a.path), a folder on the way to \(root), has an access entry that lets \(w.who) change what is in it: Domovoi won't share a folder in it."
            }
            if ok.contains(a.st.st_uid) && a.st.st_mode & 0o022 == 0 { continue }
            // Sticky (/Users/Shared): only the next name's owner can rename it.
            let nextOwner = i + 1 < above.count ? above[i + 1].st.st_uid : rst.st_uid
            if a.st.st_mode & S_ISVTX != 0 && ok.contains(nextOwner) { continue }
            return "\(a.path), a folder on the way to \(root), can be changed by an account other than root and the one that ran Setup (owner UID \(a.st.st_uid), mode \(String(a.st.st_mode & 0o7777, radix: 8))): Domovoi won't share a folder in it."
        }
        return nil
    }

    /// `name` below `dir`, a plain folder (never a link), made when missing
    /// and `make` allows it.
    static func step(_ dir: Int32, _ name: String, _ path: String, isMedia: Bool,
                     make: ((String, Bool) throws -> Void)?) throws -> (fd: Int32, made: Bool) {
        var made = false
        var fd = openat(dir, name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
        if fd < 0, errno == ENOENT, let make {
            if mkdirat(dir, name, 0o755) == 0 {
                // Recorded only when this call made it: a folder that
                // appeared meanwhile (EEXIST) is found, not Setup's.
                made = true
                try make(path, isMedia)
            } else if errno != EEXIST {
                throw HelperError("can't make \(path): \(String(cString: strerror(errno)))")
            }
            fd = openat(dir, name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
        }
        guard fd >= 0 else {
            let e = errno
            // O_NOFOLLOW|O_DIRECTORY on a link: ELOOP or (macOS) ENOTDIR.
            var st = stat()
            if e == ELOOP || (e == ENOTDIR && fstatat(dir, name, &st, AT_SYMLINK_NOFOLLOW) == 0 && st.st_mode & S_IFMT == S_IFLNK) {
                throw HelperError("\(path) is a link: Domovoi shares only a real folder, never a link (give Setup the real folder's path)")
            }
            if e == ENOTDIR { throw HelperError("\(path) is not a folder") }
            throw HelperError("can't open \(path): \(String(cString: strerror(e)))")
        }
        return (fd, made)
    }
}

extension MediaACL {
    static let perms: [acl_perm_t] = [ACL_LIST_DIRECTORY, ACL_ADD_FILE, ACL_SEARCH, ACL_ADD_SUBDIRECTORY, ACL_DELETE_CHILD,
                                      ACL_READ_ATTRIBUTES, ACL_WRITE_ATTRIBUTES, ACL_READ_EXTATTRIBUTES, ACL_WRITE_EXTATTRIBUTES,
                                      ACL_READ_SECURITY]

    /// Puts `uid`'s entry (the same as `chmod +a "\(entry(for:))"`) on the
    /// open folder `fd`, after taking off any explicit allow entry of that
    /// account, so a repair never adds it twice. By descriptor: the folder
    /// that was checked is the one changed (R7-SUPPLY2-1).
    public static func set(fd: Int32, uid: uid_t) throws { try change(fd: fd, uid: uid, add: true) }

    /// Takes `uid`'s explicit allow entries off the open folder `fd` (what
    /// `chmod -a "\(entry(for:))"` did, on the folder that was opened).
    public static func remove(fd: Int32, uid: uid_t) throws { try change(fd: fd, uid: uid, add: false) }

    static func change(fd: Int32, uid: uid_t, add: Bool) throws {
        var uu: uuid_t = (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
        guard mbr_uid_to_uuid(uid, &uu) == 0 else { throw HelperError("no directory UUID for UID \(uid)") }
        // No access list yet (ENOENT): a new one; any other failure stops.
        var acl: acl_t? = acl_get_fd_np(fd, ACL_TYPE_EXTENDED)
        if acl == nil {
            guard errno == ENOENT else { throw HelperError("can't read the access list: \(String(cString: strerror(errno)))") }
            if !add { return }
            acl = acl_init(1)
        }
        guard acl != nil else { throw HelperError("can't make an access list: \(String(cString: strerror(errno)))") }
        defer { acl_free(UnsafeMutableRawPointer(acl)) }
        // Explicit entries come first (canonical order): ours goes after them.
        var entry: acl_entry_t?
        var which = ACL_FIRST_ENTRY.rawValue
        var drop: [acl_entry_t] = []
        var explicit: Int32 = 0
        while acl_get_entry(acl, which, &entry) == 0, let e = entry {
            which = ACL_NEXT_ENTRY.rawValue
            var flags: acl_flagset_t?
            _ = acl_get_flagset_np(UnsafeMutableRawPointer(e), &flags)
            if let f = flags, acl_get_flag_np(f, ACL_ENTRY_INHERITED) == 1 { continue }
            explicit += 1
            var tag = acl_tag_t(0)
            guard acl_get_tag_type(e, &tag) == 0, tag == ACL_EXTENDED_ALLOW, let q = acl_get_qualifier(e) else { continue }
            let same = withUnsafeBytes(of: &uu) { memcmp(q, $0.baseAddress, 16) == 0 }
            acl_free(q)
            if same { drop.append(e) }
        }
        // Last first, so an entry's position never shifts under the next.
        for e in drop.reversed() where acl_delete_entry(acl, e) == 0 { explicit -= 1 }
        if !add {
            guard !drop.isEmpty else { return }
            guard acl_set_fd_np(fd, acl, ACL_TYPE_EXTENDED) == 0 else {
                throw HelperError("can't set the access list: \(String(cString: strerror(errno)))")
            }
            return
        }
        var new: acl_entry_t?
        guard acl_create_entry_np(&acl, &new, explicit) == 0, let n = new else {
            throw HelperError("can't add to the access list: \(String(cString: strerror(errno)))")
        }
        _ = acl_set_tag_type(n, ACL_EXTENDED_ALLOW)
        _ = withUnsafeMutableBytes(of: &uu) { acl_set_qualifier(n, $0.baseAddress) }
        var permset: acl_permset_t?
        _ = acl_get_permset(n, &permset)
        _ = acl_clear_perms(permset)
        for p in perms { _ = acl_add_perm(permset, p) }
        _ = acl_set_permset(n, permset)
        var flags: acl_flagset_t?
        _ = acl_get_flagset_np(UnsafeMutableRawPointer(n), &flags)
        _ = acl_clear_flags_np(flags)
        _ = acl_add_flag_np(flags, ACL_ENTRY_FILE_INHERIT)
        _ = acl_add_flag_np(flags, ACL_ENTRY_DIRECTORY_INHERIT)
        _ = acl_set_flagset_np(UnsafeMutableRawPointer(n), flags)
        guard acl_set_fd_np(fd, acl, ACL_TYPE_EXTENDED) == 0 else {
            throw HelperError("can't set the access list: \(String(cString: strerror(errno)))")
        }
    }
}
