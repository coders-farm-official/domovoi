import XCTest
@testable import DomovoiMacKit

/// Security review R7-SUPPLY2-1 (the media folders, as root sees them) and
/// R7-SUPPLY2-2 (root never chown -R's, or downloads into, the role
/// account's folders). Temporary folders only; nothing here needs root.
final class MediaGuardTests: XCTestCase {
    var base: URL!
    let fm = FileManager.default

    override func setUpWithError() throws { base = try realTempDir() }
    override func tearDownWithError() throws { if let b = base { try? fm.removeItem(at: b) } }

    /// A system layout rooted in the temporary folder (as if it were /).
    var layout: Layout { Layout(mode: .system, root: base) }
    func at(_ rel: String) -> URL { base.appendingPathComponent(rel) }
    let kinds = [MediaMount(name: "Music", hostPath: "-"), MediaMount(name: "Videos", hostPath: "-")]

    func open(_ root: String, setupUID: uid_t? = nil, make: Bool = true) throws -> MediaGuard.Opened {
        let maker: ((String, Bool) throws -> Void)? = make ? { _, _ in } : nil
        return try MediaGuard.open(root: at(root).path, kinds: kinds, layout: layout, setupUID: setupUID, make: maker)
    }

    func testRootsUnderSystemFoldersAreRefused() {
        let l = Layout.system
        for bad in ["/", "/Users", "/Users/Shared", "/Volumes", "/Users/alex",
                    "/Library/Media", "/library/application support/Domovoi/share/launchd", "/LIBRARY/x",
                    "/System/Volumes/Data/Users/Shared/Domovoi", "/Applications/Media", "/private/tmp/m", "/private/var/m",
                    "/var/root/m", "/tmp/m", "/etc/m", "/usr/local/m", "/opt/m", "/bin/m", "/sbin/m", "/cores/m", "/dev/m",
                    "/Users/Shared/../../Library/x", "relative/m"] {
            XCTAssertNotNil(MediaGuard.pathProblem(bad, layout: l), bad)
        }
        for good in ["/Users/Shared/Domovoi", "/Users/alex/Media", "/Volumes/Media/Domovoi", "/Users/Shared/Domovoi/../Media"] {
            XCTAssertNil(MediaGuard.pathProblem(good, layout: l), good)
        }
        // Below a test root, the same rules hold for what is below it.
        XCTAssertNotNil(MediaGuard.pathProblem(at("Library/Application Support/Domovoi/share").path, layout: layout))
        XCTAssertNil(MediaGuard.pathProblem(at("Users/Shared/Domovoi").path, layout: layout))
        XCTAssertNotNil(MediaGuard.pathProblem("/Users/Shared/Domovoi", layout: layout), "outside the layout's root")
        // And through InstallOptions.check.
        var o = InstallOptions(layout: .system, ports: Ports.real, ollama: .own, internet: "never", tier: .floor, size: VMSize(cpus: 2, memoryGiB: 6, diskGiB: 40),
                               mediaRoot: "/library/Application Support/Domovoi/share", mediaNames: ["Music"], timezone: nil,
                               share: base, provision: nil, launchdDomain: "system")
        o.role = Names.roleAccount
        XCTAssertThrowsError(try o.check(), "case doesn't hide /Library on APFS")
    }

    func testPlainFoldersAreMadeAndOpened() throws {
        try fm.createDirectory(at: at("Users/Shared"), withIntermediateDirectories: true)
        var made: [(String, Bool)] = []
        let o = try MediaGuard.open(root: at("Users/Shared/Domovoi").path, kinds: kinds, layout: layout, setupUID: nil) { made.append(($0, $1)) }
        XCTAssertEqual(made.map(\.0), ["Users/Shared/Domovoi", "Users/Shared/Domovoi/Music", "Users/Shared/Domovoi/Videos"].map { at($0).path })
        XCTAssertTrue(made.allSatisfy(\.1))
        XCTAssertTrue(o.root.made)
        XCTAssertEqual(o.mounts.map(\.hostPath), [at("Users/Shared/Domovoi/Music").path, at("Users/Shared/Domovoi/Videos").path])
        // Again: all there, nothing made.
        let again = try open("Users/Shared/Domovoi", make: false)
        XCTAssertFalse(again.all.contains { $0.made })
    }

    func testALinkInPlaceOfAKindFolderIsRefused() throws {
        try fm.createDirectory(at: at("Users/Shared/Domovoi"), withIntermediateDirectories: true)
        try fm.createDirectory(at: at("Library/Application Support/Domovoi/share/launchd"), withIntermediateDirectories: true)
        try fm.createSymbolicLink(atPath: at("Users/Shared/Domovoi/Music").path, withDestinationPath: at("Library/Application Support/Domovoi/share/launchd").path)
        XCTAssertThrowsError(try open("Users/Shared/Domovoi")) { XCTAssertTrue("\($0)".contains("Music is a link"), "\($0)") }
        // A link to a folder that would pass on its own is refused too.
        try fm.removeItem(at: at("Users/Shared/Domovoi/Music"))
        try fm.createDirectory(at: at("Users/Shared/Elsewhere"), withIntermediateDirectories: true)
        try fm.createSymbolicLink(atPath: at("Users/Shared/Domovoi/Music").path, withDestinationPath: "../Elsewhere")
        XCTAssertThrowsError(try open("Users/Shared/Domovoi"))
        // A file in its place: not a folder.
        try fm.removeItem(at: at("Users/Shared/Domovoi/Music"))
        fm.createFile(atPath: at("Users/Shared/Domovoi/Music").path, contents: Data())
        XCTAssertThrowsError(try open("Users/Shared/Domovoi")) { XCTAssertTrue("\($0)".contains("not a folder"), "\($0)") }
    }

    func testALinkAsTheMediaRootOrOnTheWayIsRefused() throws {
        try fm.createDirectory(at: at("Users/Shared"), withIntermediateDirectories: true)
        try fm.createDirectory(at: at("Library/Application Support/Domovoi/share"), withIntermediateDirectories: true)
        try fm.createSymbolicLink(atPath: at("Users/Shared/Domovoi").path, withDestinationPath: at("Library/Application Support/Domovoi/share").path)
        XCTAssertThrowsError(try open("Users/Shared/Domovoi")) { XCTAssertTrue("\($0)".contains("Domovoi is a link"), "\($0)") }
        XCTAssertFalse(fm.fileExists(atPath: at("Library/Application Support/Domovoi/share/Music").path), "nothing made through the link")
        // A link further up (the root's parent).
        try fm.createDirectory(at: at("Volumes/Real/Domovoi"), withIntermediateDirectories: true)
        try fm.createSymbolicLink(atPath: at("Volumes/Disk").path, withDestinationPath: at("Volumes/Real").path)
        XCTAssertThrowsError(try open("Volumes/Disk/Domovoi")) { XCTAssertTrue("\($0)".contains("Disk is a link"), "\($0)") }
        XCTAssertFalse(fm.fileExists(atPath: at("Volumes/Real/Domovoi/Music").path))
        XCTAssertNoThrow(try open("Volumes/Real/Domovoi"))
    }

    func testTheRootAndTheFoldersAboveItAreOnlyRootsOrTheSetupAccounts() throws {
        let rootURL = at("Users/Shared/Domovoi")
        try fm.createDirectory(at: rootURL, withIntermediateDirectories: true)
        func mode(_ u: URL) -> mode_t { var st = stat(); lstat(u.path, &st); return st.st_mode & 0o7777 }
        // A root that isn't the Setup account's (nor root's).
        XCTAssertThrowsError(try open("Users/Shared/Domovoi", setupUID: getuid() + 1)) { XCTAssertTrue("\($0)".contains("belongs to another account"), "\($0)") }
        XCTAssertNoThrow(try open("Users/Shared/Domovoi", setupUID: getuid()))
        // A root other accounts can change.
        chmod(rootURL.path, 0o775)
        XCTAssertThrowsError(try open("Users/Shared/Domovoi", setupUID: getuid())) { XCTAssertTrue("\($0)".contains("can be changed by the Mac's other accounts"), "\($0)") }
        // ... unless it is one an earlier Setup made: closed first, then fine.
        var notes: [String] = []
        XCTAssertNoThrow(try MediaGuard.open(root: rootURL.path, kinds: kinds, layout: layout, setupUID: getuid(), closeRoot: true,
                                             log: { notes.append($0) }, make: nil))
        XCTAssertEqual(mode(rootURL), 0o755)
        XCTAssertTrue(notes.contains { $0.contains("no longer writable") }, "\(notes)")
        // A folder above it that anyone can change: refused...
        chmod(at("Users/Shared").path, 0o777)
        XCTAssertThrowsError(try open("Users/Shared/Domovoi", setupUID: getuid())) { XCTAssertTrue("\($0)".contains("a folder on the way"), "\($0)") }
        // ... unless it is sticky and the next name is the account's, as /Users/Shared is.
        chmod(at("Users/Shared").path, 0o1777)
        XCTAssertNoThrow(try open("Users/Shared/Domovoi", setupUID: getuid()))
        chmod(at("Users/Shared").path, 0o755)
    }

    /// R7F-HOSTS-3: an access entry that lets another account add, remove
    /// or rename names in the root or a folder above it is refused like a
    /// group-writable mode. A real entry, on a real folder: an owner may put
    /// one on its own folder for any account, here `nobody`.
    func testAnAccessEntryForAnotherAccountIsRefused() throws {
        let rootURL = at("Users/Shared/Domovoi")
        try fm.createDirectory(at: rootURL, withIntermediateDirectories: true)
        let other = try XCTUnwrap(getpwnam("nobody")).pointee.pw_uid
        XCTAssertNotEqual(other, getuid())
        func onFolder(_ u: URL, _ body: (Int32) throws -> Void) throws {
            let fd = Darwin.open(u.path, O_RDONLY | O_DIRECTORY)
            XCTAssertGreaterThanOrEqual(fd, 0)
            defer { close(fd) }
            try body(fd)
        }
        XCTAssertNoThrow(try open("Users/Shared/Domovoi", setupUID: getuid()))
        // On the root: refused, unless it is the role account's own entry.
        try onFolder(rootURL) { try MediaACL.set(fd: $0, uid: other) }
        try onFolder(rootURL) { XCTAssertEqual(MediaGuard.aclWriters(fd: $0), [MediaGuard.ACLWriter(uid: other, who: "UID \(other)")], "read back") }
        XCTAssertThrowsError(try open("Users/Shared/Domovoi", setupUID: getuid())) {
            XCTAssertTrue("\($0)".contains("has an access entry that lets UID \(other)"), "\($0)")
        }
        XCTAssertNoThrow(try MediaGuard.open(root: rootURL.path, kinds: kinds, layout: layout, setupUID: getuid(), roleUID: other, make: nil),
                         "the role account's own entry on the root")
        try onFolder(rootURL) { try MediaACL.remove(fd: $0, uid: other) }
        XCTAssertNoThrow(try open("Users/Shared/Domovoi", setupUID: getuid()))
        // On a folder above it: refused, the role account's too.
        try onFolder(at("Users/Shared")) { try MediaACL.set(fd: $0, uid: other) }
        XCTAssertThrowsError(try MediaGuard.open(root: rootURL.path, kinds: kinds, layout: layout, setupUID: getuid(), roleUID: other, make: nil)) {
            XCTAssertTrue("\($0)".contains("a folder on the way to"), "\($0)")
        }
        try onFolder(at("Users/Shared")) { try MediaACL.remove(fd: $0, uid: other) }
        // The Setup account's own entry is its business.
        try onFolder(rootURL) { try MediaACL.set(fd: $0, uid: getuid()) }
        XCTAssertNoThrow(try open("Users/Shared/Domovoi", setupUID: getuid()))
        try onFolder(rootURL) { try MediaACL.remove(fd: $0, uid: getuid()) }
        // No list at all: no writers.
        try onFolder(rootURL) { XCTAssertEqual(MediaGuard.aclWriters(fd: $0), []) }
    }

    /// A group's entry, or one that can't be told, is never trusted.
    func testAGroupOrUnknownWriterIsRefused() throws {
        try fm.createDirectory(at: at("Users/Shared/Domovoi"), withIntermediateDirectories: true)
        let fd = Darwin.open(at("Users/Shared/Domovoi").path, O_RDONLY | O_DIRECTORY)
        defer { close(fd) }
        var st = stat()
        XCTAssertEqual(fstat(fd, &st), 0)
        for w in [MediaGuard.ACLWriter(uid: nil, who: "group 20"), MediaGuard.ACLWriter(uid: nil, who: "an entry for an unknown account")] {
            let why = MediaGuard.ownershipProblem(root: "/m", rootStat: st, above: [], trusted: getuid(), rootFD: fd, rootWriters: [w], roleUID: 0)
            XCTAssertTrue(why?.contains("lets \(w.who) change") == true, why ?? "nil")
        }
        XCTAssertNil(MediaGuard.ownershipProblem(root: "/m", rootStat: st, above: [], trusted: getuid(), rootFD: fd,
                                                 rootWriters: [MediaGuard.ACLWriter(uid: 0, who: "UID 0")]))
    }

    func testARootInAnotherAccountsHomeIsRefused() throws {
        try fm.createDirectory(at: at("Users/bob/Media"), withIntermediateDirectories: true)
        // The home (and the root) are this test's account's.
        XCTAssertThrowsError(try open("Users/bob/Media", setupUID: getuid() + 1)) { XCTAssertTrue("\($0)".contains("another account's home"), "\($0)") }
        XCTAssertNoThrow(try open("Users/bob/Media", setupUID: getuid()))
        XCTAssertNoThrow(try open("Users/bob/Media", setupUID: nil), "a repair: the root's owner is the home's")
    }
}

final class RoleTreeTests: XCTestCase {
    var base: URL!
    let fm = FileManager.default

    override func setUpWithError() throws { base = try realTempDir() }
    override func tearDownWithError() throws { if let b = base { try? fm.removeItem(at: b) } }

    func gid(_ u: URL) throws -> gid_t {
        var st = stat()
        guard lstat(u.path, &st) == 0 else { throw HelperError("no \(u.path)") }
        return st.st_gid
    }

    /// A group this account is in other than `g` (a non-root account may
    /// give its own files to such a group), or nil.
    func otherGroup(than g: gid_t) -> gid_t? {
        var groups = [gid_t](repeating: 0, count: 64)
        let n = getgroups(64, &groups)
        return groups.prefix(Int(max(n, 0))).first { $0 != g }
    }

    func testAHardLinkedFileAndALinkAreSkippedTheRestIsGiven() throws {
        let tree = base.appendingPathComponent("models")
        try fm.createDirectory(at: tree.appendingPathComponent("blobs/sub"), withIntermediateDirectories: true)
        fm.createFile(atPath: tree.appendingPathComponent("blobs/sub/plain").path, contents: Data("x".utf8))
        let outside = base.appendingPathComponent("not-the-roles")
        fm.createFile(atPath: outside.path, contents: Data("root's".utf8))
        XCTAssertEqual(link(outside.path, tree.appendingPathComponent("blobs/hard").path), 0)
        let outside2 = base.appendingPathComponent("not-the-roles-2")
        fm.createFile(atPath: outside2.path, contents: Data("root's".utf8))
        try fm.createSymbolicLink(atPath: tree.appendingPathComponent("soft").path, withDestinationPath: outside2.path)

        let start = try gid(outside)
        let to = otherGroup(than: start) ?? start
        let r = try RoleTree.give(tree.path, uid: getuid(), gid: to, mode: 0o755)
        XCTAssertEqual(r.hardLinked, ["blobs/hard"])
        XCTAssertEqual(r.skipped, ["soft"])
        XCTAssertEqual(try gid(outside), start, "the hard-linked file is not handed over")
        XCTAssertEqual(try gid(outside2), start, "the link is not followed")
        XCTAssertEqual(try gid(tree.appendingPathComponent("blobs/sub/plain")), to)
        XCTAssertEqual(try gid(tree.appendingPathComponent("blobs/sub")), to)
        XCTAssertEqual(try gid(tree), to)
        if to != start { XCTAssertEqual(r.changed, 4, "models, blobs, sub, plain") }

        // The top itself must be a plain folder.
        let l = base.appendingPathComponent("models-link")
        try fm.createSymbolicLink(atPath: l.path, withDestinationPath: tree.path)
        XCTAssertThrowsError(try RoleTree.give(l.path, uid: getuid(), gid: to, mode: 0o755))
    }
}

/// The installer with the guards: a link put in for a kind folder gets no
/// access entry, and the speech model is fetched into the cache.
extension InstallerTests {
    func testSystemInstallRefusesALinkPutInForAKindFolder() throws {
        _ = try systemRoot()
        let l = layout
        let target = l.share.appendingPathComponent("vm")
        try FileManager.default.createDirectory(at: l.defaultMediaRoot, withIntermediateDirectories: true)
        try FileManager.default.createSymbolicLink(atPath: l.defaultMediaRoot.appendingPathComponent("Music").path, withDestinationPath: target.path)
        XCTAssertThrowsError(try installer(options()).run()) { XCTAssertTrue("\($0)".contains("is a link"), "\($0)") }
        XCTAssertTrue(progress.events.contains { $0.0 == "media" && $0.1 == "fail" })
        XCTAssertTrue(fileOps.acls.isEmpty, "no access entry anywhere: \(fileOps.acls)")
        XCTAssertFalse(runner.calls.contains { $0.executable == MediaACL.chmod })
    }

    func testSystemRepairRefusesAMediaRootSwappedForALinkAndRendersOnlyCheckedMounts() throws {
        _ = try systemRoot()
        let l = layout
        var o = try options()
        o.mediaOwner = String(cString: getpwuid(getuid())!.pointee.pw_name)
        try installer(o).run()
        // Setup's folders: the root closed to other accounts, the kinds open to staff.
        func mode(_ u: URL) -> mode_t { var st = stat(); lstat(u.path, &st); return st.st_mode & 0o777 }
        XCTAssertEqual(mode(l.defaultMediaRoot), 0o755)
        XCTAssertEqual(mode(l.defaultMediaRoot.appendingPathComponent("Music")), 0o775)
        XCTAssertEqual(fileOps.groups[l.defaultMediaRoot.appendingPathComponent("Music").path], "staff")
        XCTAssertFalse(runner.calls.contains { $0.executable == "/usr/bin/chgrp" })
        let yaml = try String(contentsOf: l.renderedVMConfig, encoding: .utf8)
        XCTAssertTrue(yaml.contains(l.defaultMediaRoot.appendingPathComponent("Videos").path))

        // An earlier Setup's group-writable root is closed on the next repair.
        chmod(l.defaultMediaRoot.path, 0o775)
        try installer(try options()).run()
        XCTAssertEqual(mode(l.defaultMediaRoot), 0o755)

        // Videos swapped for a link: the media step and the VM's settings refuse it.
        let videos = l.defaultMediaRoot.appendingPathComponent("Videos")
        try FileManager.default.removeItem(at: videos)
        try FileManager.default.createSymbolicLink(atPath: videos.path, withDestinationPath: l.launchDaemons.path)
        fileOps.acls = [:]
        XCTAssertThrowsError(try installer(try options()).runStep("vm-config")) { XCTAssertTrue("\($0)".contains("Videos is a link"), "\($0)") }
        XCTAssertThrowsError(try installer(try options()).run())
        XCTAssertNil(fileOps.acls[videos.path])
        XCTAssertEqual(try String(contentsOf: l.renderedVMConfig, encoding: .utf8), yaml, "the VM's settings were not rewritten")

        // An older Setup's 0775 root is closed even when a kind folder is
        // then refused (delta item 4): before the kind folders are opened.
        chmod(l.defaultMediaRoot.path, 0o775)
        XCTAssertThrowsError(try installer(try options()).run())
        XCTAssertEqual(mode(l.defaultMediaRoot), 0o755)
        // The Setup account was recorded for the repairs, which run without it.
        XCTAssertEqual(try RecordStore.load(l.installRecord)?.mediaOwnerUID, Int(getuid()))
    }

    func testTheSpeechModelIsFetchedIntoTheCacheAndCopiedInByTheRoleAccount() throws {
        _ = try systemRoot()
        try addSttPins()
        try placeWhisperServer()
        let inst = try installer(try options())
        inst.sttWait = 4
        try inst.run()
        let l = layout
        let curl = try XCTUnwrap(runner.calls.first { $0.executable == "/usr/bin/curl" && $0.arguments.last!.contains("ggml-") })
        let out = curl.arguments[curl.arguments.firstIndex(of: "-o")! + 1]
        XCTAssertTrue(out.hasPrefix(l.cache.path + "/"), "downloaded as root into the root-owned cache: \(out)")
        XCTAssertFalse(runner.calls.contains { $0.executable == "/usr/bin/curl" && $0.arguments.contains { $0.hasPrefix(l.sttModels.path) } })
        let cp = try XCTUnwrap(runner.calls.first { $0.executable == Lima.sudo && $0.arguments.contains("/bin/cp") })
        XCTAssertEqual(Array(cp.arguments.prefix(3)), ["-n", "-u", "_domovoi"])
        XCTAssertEqual(cp.arguments.last, l.sttModels.appendingPathComponent("ggml-small.en.bin.part").path)
        XCTAssertEqual(try Data(contentsOf: l.sttModels.appendingPathComponent("ggml-small.en.bin")), blobs["stt"])
        XCTAssertFalse(contents(l.cache).contains("ggml-small.en.bin"), "one copy on disk")
        XCTAssertEqual(fileOps.trees[l.sttModels.path], "_domovoi")

        // A repair with the model in place fetches and copies nothing.
        runner.calls = []
        let again = try installer(try options())
        again.sttWait = 4
        try again.run()
        XCTAssertFalse(runner.calls.contains { $0.executable == "/usr/bin/curl" && $0.arguments.last!.contains("ggml-") })
        XCTAssertFalse(runner.calls.contains { $0.executable == Lima.sudo && $0.arguments.contains("/bin/cp") })
    }
}
