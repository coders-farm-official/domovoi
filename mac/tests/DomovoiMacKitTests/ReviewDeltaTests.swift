import XCTest
@testable import DomovoiMacKit

/// The security review's delta on R7 (items 2, 3, 5-8, 10; items 1 and 4
/// are in MediaGuardAndRoleTreeTests). Temporary folders only, no root.
final class ReviewDeltaTests: XCTestCase {
    var base: URL!
    let fm = FileManager.default
    override func setUpWithError() throws { base = try realTempDir() }
    override func tearDownWithError() throws { if let b = base { try? fm.removeItem(at: b) } }

    // Item 7: the access entry, really set and taken off by descriptor.
    func lsACL(_ path: String) throws -> String {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/ls")
        p.arguments = ["-led", path]
        let out = Pipe()
        p.standardOutput = out
        try p.run()
        p.waitUntilExit()
        return String(decoding: out.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
    }

    func testTheMediaEntryIsReallySetOnceAndTakenOff() throws {
        let d = base.appendingPathComponent("media")
        try fm.createDirectory(at: d, withIntermediateDirectories: false)
        let fd = open(d.path, O_RDONLY | O_DIRECTORY)
        XCTAssertGreaterThanOrEqual(fd, 0)
        defer { close(fd) }
        let me = String(cString: getpwuid(getuid())!.pointee.pw_name)
        try MediaACL.remove(fd: fd, uid: getuid())   // none yet: nothing to do
        try MediaACL.set(fd: fd, uid: getuid())
        try MediaACL.set(fd: fd, uid: getuid())
        let shown = try lsACL(d.path)
        XCTAssertEqual(shown.components(separatedBy: "user:\(me) allow ").count - 1, 1, "once, however often it is set: \(shown)")
        XCTAssertTrue(shown.contains(MediaACL.rights), "the same rights as chmod +a: \(shown)")
        try MediaACL.remove(fd: fd, uid: getuid())
        XCTAssertFalse(try lsACL(d.path).contains("allow"), "taken off")
    }

    // Item 6: part sizes that overflow are refused, never a trap.
    func testPartSizesThatOverflowAreRefused() throws {
        var idx = KitIndex()
        idx.files["big"] = KitIndex.Entry(path: "big", size: 10, sha256: "", parts: [
            KitIndex.Part(path: "big.part1", size: Int64.max, sha256: ""), KitIndex.Part(path: "big.part2", size: 2, sha256: "")])
        let folder = try XCTUnwrap(KitFolder(base))
        let src = KitSource(root: base, folder: folder, index: idx, sums: [:], report: KitReport(root: base.path), models: [], tier: .floor)
        XCTAssertThrowsError(try src.data("big", max: Int64.max)) { XCTAssertTrue("\($0)".contains("don't add up"), "\($0)") }
    }

    // Item 3: the kit's folder is the one checked, or nothing is shared.
    func testAKitFolderSwappedAfterTheCheckIsNoticed() throws {
        let k = base.appendingPathComponent("KIT")
        try fm.createDirectory(at: k, withIntermediateDirectories: false)
        let f = try XCTUnwrap(KitFolder(k))
        XCTAssertTrue(f.stillThere())
        try fm.moveItem(at: k, to: base.appendingPathComponent("KIT-old"))
        try fm.createDirectory(at: k, withIntermediateDirectories: false)
        XCTAssertFalse(f.stillThere(), "another folder at the same path")
    }

    // Item 8: the host agent's log, read without blocking or following a link.
    func testTheTailOfALogIsReadSafely() throws {
        let log = base.appendingPathComponent("ha.stdout.log")
        try (String(repeating: "x", count: 300_000) + "\n{\"status\":{\"running\":true}}\n").write(to: log, atomically: true, encoding: .utf8)
        let t = try XCTUnwrap(Installer.tail(log.path, max: 1024))
        XCTAssertLessThanOrEqual(t.utf8.count, 1024)
        XCTAssertTrue(t.hasSuffix("{\"status\":{\"running\":true}}\n"))
        let fifo = base.appendingPathComponent("fifo.log")
        XCTAssertEqual(mkfifo(fifo.path, 0o644), 0)
        XCTAssertNil(Installer.tail(fifo.path, max: 1024), "a FIFO: never blocks")
        let link = base.appendingPathComponent("link.log")
        try fm.createSymbolicLink(atPath: link.path, withDestinationPath: log.path)
        XCTAssertNil(Installer.tail(link.path, max: 1024), "a link: not followed")
    }
}

extension OfflineKitTests {
    // Item 5: what isn't the kit's is found by descriptor, and capped.
    func testWhatIsUnaccountedIsCappedAndALinksTargetNeverListed() throws {
        try kit.write(to: root)
        let k = try XCTUnwrap(OfflineKit.check(root: root, want: try want(), volumes: volumes).1)
        let target = base.appendingPathComponent("someone-elses")
        try FileManager.default.createDirectory(at: target, withIntermediateDirectories: false)
        FileManager.default.createFile(atPath: target.appendingPathComponent("private-name").path, contents: Data())
        try FileManager.default.createSymbolicLink(atPath: root.appendingPathComponent("extra").path, withDestinationPath: target.path)
        for i in 0..<80 { FileManager.default.createFile(atPath: root.appendingPathComponent("junk\(i)").path, contents: Data()) }
        let found = OfflineKit.unaccounted(root: root, index: k.index, volumeRoot: true)
        XCTAssertTrue(found.contains { $0.hasPrefix("extra is a link") }, "\(found.prefix(3))")
        XCTAssertFalse(found.joined().contains("private-name"), "the link's target is never listed")
        XCTAssertLessThanOrEqual(found.count, OfflineKit.maxFound + 1, "capped")
        XCTAssertEqual(found.last, "And more: Setup stopped looking.")
    }
}

extension InstallerTests {
    // Item 3: a stick swapped after the check never reaches the VM.
    func testAKitSwappedAfterTheCheckIsNotSharedIntoTheVM() throws {
        let (k, root, volumes) = try kitSetUp()
        let o = try kitOptions(k, root, volumes)
        // Another folder now at the kit's path (the stick taken out, another put in).
        try FileManager.default.moveItem(at: root, to: root.deletingLastPathComponent().appendingPathComponent("OLD"))
        try FileManager.default.copyItem(at: root.deletingLastPathComponent().appendingPathComponent("OLD"), to: root)
        XCTAssertThrowsError(try installer(o).run()) { XCTAssertTrue("\($0)".contains("not the one Setup checked"), "\($0)") }
        XCTAssertFalse(FileManager.default.fileExists(atPath: layout.renderedVMConfig.path), "no VM settings name it")
    }

    // Item 10: a media folder that is now a link keeps its record entry.
    func testAKeepDataUninstallKeepsTheEntryOfAMediaFolderNowALink() throws {
        _ = try systemRoot()
        try installer(options()).run()
        let music = layout.defaultMediaRoot.appendingPathComponent("Music")
        try FileManager.default.removeItem(at: music)
        try FileManager.default.createSymbolicLink(atPath: music.path, withDestinationPath: layout.defaultMediaRoot.appendingPathComponent("Videos").path)
        let r = try uninstall(everything: false)
        XCTAssertTrue(r.left.contains { $0.hasPrefix(music.path) }, "\(r.left)")
        XCTAssertTrue(try XCTUnwrap(try RecordStore.load(layout.installRecord)).has(.acl, path: music.path, label: "_domovoi"))
    }
}
