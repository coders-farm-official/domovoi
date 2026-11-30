import XCTest
@testable import DomovoiMacKit

/// Security review R7-HOSTKIT-4..7 through the installer's, the
/// uninstaller's and the update helper's own fixtures (HOSTKIT-2 and -3 are
/// in OfflineKitTests). Temporary folders only; nothing here needs root.
extension HelperUpdateTests {
    func copies() -> [String] {
        MacReleaseNames.all.filter { FileManager.default.fileExists(atPath: runDir.appendingPathComponent($0).path) }
    }

    func testAHardLinkedOrSomeoneElsesDownloadIsRefusedAndNoCopyLeft() throws {
        // A hard link in the download (to a file of the right bytes): refused.
        let p = from.appendingPathComponent(MacReleaseNames.manifestSig)
        let other = dir.appendingPathComponent("other")
        try FileManager.default.moveItem(at: p, to: other)
        XCTAssertEqual(link(other.path, p.path), 0)
        var r = helper().run(request())
        XCTAssertEqual(r.outcome, MacOutcome.noSignedSetup)
        XCTAssertTrue(r.error!.contains("more than one link"), r.error!)
        XCTAssertEqual(copies(), [], "no copy left behind")
        XCTAssertTrue(runner.ran("installer").isEmpty)
        try FileManager.default.removeItem(at: p)
        try FileManager.default.moveItem(at: other, to: p)

        // Files that aren't the account's own: refused.
        let h = helper()
        h.ownsCopy = { _, _ in false }
        try? FileManager.default.removeItem(at: runDir)
        r = h.run(request())
        XCTAssertEqual(r.outcome, MacOutcome.noSignedSetup)
        XCTAssertTrue(r.error!.contains("not that account's own file"), r.error!)
        XCTAssertEqual(copies(), [])
    }

    func testAFolderOnTheWaySwappedForALinkIsRefused() throws {
        // The account moves its updates folder away and puts a link to it in
        // its place: the run folder's path still leads to the same files, but
        // through a link, which the open from the home folder refuses.
        let updates = MacUpdateRun.userRoot(home: home)
        let moved = dir.appendingPathComponent("elsewhere-updates")
        try FileManager.default.moveItem(at: updates, to: moved)
        try FileManager.default.createSymbolicLink(atPath: updates.path, withDestinationPath: moved.path)
        let r = helper().run(request())
        XCTAssertEqual(r.outcome, MacOutcome.failed)
        XCTAssertTrue(r.error!.contains("updates is a link or not a folder"), r.error!)
        XCTAssertEqual(copies(), [])
        XCTAssertTrue(runner.ran("installer").isEmpty)
        // The run folder itself as a link: refused too.
        try FileManager.default.removeItem(at: updates)
        try FileManager.default.createDirectory(at: updates, withIntermediateDirectories: false)
        try FileManager.default.createSymbolicLink(atPath: updates.appendingPathComponent(run).path, withDestinationPath: moved.appendingPathComponent(run).path)
        try? FileManager.default.removeItem(at: runDir)
        XCTAssertEqual(helper().run(request()).outcome, MacOutcome.failed)
    }

    func testCopiesAreRootsAloneUntilCheckedAndAllGoOnARefusal() throws {
        var pkg = try Data(contentsOf: from.appendingPathComponent(MacReleaseNames.package))
        pkg[5] ^= 1
        try pkg.write(to: from.appendingPathComponent(MacReleaseNames.package))
        XCTAssertFalse(helper().run(request()).ok)
        XCTAssertEqual(copies(), [], "the small files go with the refused package")

        try? FileManager.default.removeItem(at: runDir)
        pkg[5] ^= 1
        try pkg.write(to: from.appendingPathComponent(MacReleaseNames.package))
        XCTAssertTrue(helper().run(request()).ok)
        for n in MacReleaseNames.all {
            let mode = (try FileManager.default.attributesOfItem(atPath: runDir.appendingPathComponent(n).path)[.posixPermissions] as? NSNumber)?.intValue
            XCTAssertEqual(mode, n == MacReleaseNames.package ? 0o600 : 0o644, n)
        }
    }
}

extension InstallerTests {
    func testASystemKitInstallStagesTheModelsAndTheRoleAccountCopiesThemIn() throws {
        _ = try systemRoot()
        let (k, root, volumes) = try kitSetUp()
        try installer(kitOptions(k, root, volumes)).run()
        let l = layout
        for m in kitModels.models where m.tier == "floor" {
            XCTAssertEqual(try Data(contentsOf: l.ollamaModels.appendingPathComponent(m.pin.manifestRelative)), m.manifest, m.tag)
        }
        let cps = runner.calls.filter { $0.executable == Lima.sudo && $0.arguments.contains("/bin/cp") }
        XCTAssertEqual(cps.map { $0.arguments.last! }, [l.ollamaModels.appendingPathComponent("blobs").path, l.ollamaModels.appendingPathComponent("manifests").path],
                       "blobs before manifests, by the role account")
        XCTAssertTrue(cps.allSatisfy { Array($0.arguments.prefix(3)) == ["-n", "-u", "_domovoi"] && $0.arguments.contains("-c") })
        XCTAssertFalse(FileManager.default.fileExists(atPath: l.cache.appendingPathComponent("kit-models").path), "the staging folder is gone")
    }

    /// The seed folder's models (--seed-models) go in as the role account,
    /// like the kit's: root never writes in the role account's models
    /// folder, so Ollama can pull over or delete what is there.
    func testASystemInstallSeedsTheModelsAsTheRoleAccount() throws {
        _ = try systemRoot()
        let fm = FileManager.default
        let seed = prefix.deletingLastPathComponent().appendingPathComponent("seed-models")
        try fm.createDirectory(at: seed.appendingPathComponent("blobs"), withIntermediateDirectories: true)
        try fm.createDirectory(at: seed.appendingPathComponent("manifests/registry.ollama.ai/library/m"), withIntermediateDirectories: true)
        try Data("blob".utf8).write(to: seed.appendingPathComponent("blobs/sha256-aa"))
        try Data("{}".utf8).write(to: seed.appendingPathComponent("manifests/registry.ollama.ai/library/m/latest"))
        var o = try options()
        o.seedModels = seed
        try installer(o).run()
        let l = layout
        let cps = runner.calls.filter { $0.executable == Lima.sudo && $0.arguments.contains("/bin/cp") }
        XCTAssertEqual(cps.map { $0.arguments.last! }, [l.ollamaModels.appendingPathComponent("blobs").path, l.ollamaModels.appendingPathComponent("manifests").path])
        XCTAssertTrue(cps.allSatisfy { Array($0.arguments.prefix(3)) == ["-n", "-u", "_domovoi"] && $0.arguments.contains("-c") })
        XCTAssertEqual(try Data(contentsOf: l.ollamaModels.appendingPathComponent("blobs/sha256-aa")), Data("blob".utf8))
        // Everything in the models folder is the role account's: none of it root's.
        let e = fm.enumerator(atPath: l.ollamaModels.path)
        var all: [String] = []
        while let rel = e?.nextObject() as? String { all.append(rel) }
        XCTAssertEqual(all.count, 7, "\(all)")
        for rel in all { XCTAssertEqual(fileOps.owners[l.ollamaModels.appendingPathComponent(rel).path], "_domovoi", rel) }
    }

    /// The role account's stand-in cp refuses a folder root made in its
    /// tree (a root-owned result): what the seed check above relies on.
    func testTheRoleAccountsCopyCantWriteInAFolderRootMade() throws {
        _ = try systemRoot()
        try installer(try options()).run()
        let l = layout
        let src = prefix.deletingLastPathComponent().appendingPathComponent("src")
        try FileManager.default.createDirectory(at: src, withIntermediateDirectories: true)
        try Data("x".utf8).write(to: src.appendingPathComponent("f"))
        // Made by root after the tree was given: not the role account's.
        let rootMade = l.ollamaModels.appendingPathComponent("blobs")
        try FileManager.default.createDirectory(at: rootMade, withIntermediateDirectories: true)
        let r = try runner.run(Command(Lima.sudo, ["-n", "-u", "_domovoi", "/usr/bin/env", "PATH=/usr/bin", "/bin/cp", "-c", "-R", "--", src.path + "/", rootMade.path],
                                       currentDirectory: "/"))
        XCTAssertFalse(r.ok)
        XCTAssertTrue(r.stderr.contains("Permission denied"), r.stderr)
    }

    /// A second account's Repair (its own --for-uid) on the first account's
    /// install: the recorded media owner is kept, the repair passes, and so
    /// does every later repair (which runs without --for-uid).
    func testARepairByAnotherAccountKeepsTheRecordedMediaOwner() throws {
        _ = try systemRoot()
        let l = layout
        let me = String(cString: getpwuid(getuid())!.pointee.pw_name)
        let other = try XCTUnwrap(["nobody", "daemon"].first { (n: String) -> Bool in
            guard let pw = getpwnam(n) else { return false }
            return pw.pointee.pw_uid != getuid()
        })
        var o = try options()
        o.mediaOwner = me
        try installer(o).run()
        XCTAssertEqual(try RecordStore.load(l.installRecord)?.mediaOwnerUID, Int(getuid()))

        // The other account clicks Repair; a kind folder gone meanwhile is
        // made again, and given to the recorded owner, not to the clicker.
        let videos = l.defaultMediaRoot.appendingPathComponent("Videos")
        try FileManager.default.removeItem(at: videos)
        fileOps.owners[videos.path] = nil
        var b = try options()
        b.mediaOwner = other
        b.isRepair = true
        try installer(b).run()
        XCTAssertEqual(try RecordStore.load(l.installRecord)?.mediaOwnerUID, Int(getuid()), "the record is unchanged")
        XCTAssertEqual(fileOps.owners[videos.path], me)

        // A later repair (an update's: no --for-uid) still passes.
        var later = try options()
        later.isRepair = true
        try installer(later).run()
        XCTAssertEqual(try RecordStore.load(l.installRecord)?.mediaOwnerUID, Int(getuid()))
    }

    func testTheUninstallLeavesALinkPutInForAMediaFolderAlone() throws {
        _ = try systemRoot()
        try installer(options()).run()
        let l = layout
        let music = l.defaultMediaRoot.appendingPathComponent("Music")
        let target = l.root.appendingPathComponent("Users/Shared/target")
        try FileManager.default.createDirectory(at: target, withIntermediateDirectories: true)
        try FileManager.default.removeItem(at: music)
        try FileManager.default.createSymbolicLink(atPath: music.path, withDestinationPath: target.path)
        let r = try uninstall(everything: true)
        XCTAssertNil(fileOps.aclsRemoved[music.path], "nothing taken off through the link")
        XCTAssertEqual(fileOps.aclsRemoved[l.defaultMediaRoot.appendingPathComponent("Videos").path], "_domovoi")
        XCTAssertTrue(r.left.contains { $0.hasPrefix(music.path) }, "\(r.left)")
        XCTAssertTrue(FileManager.default.fileExists(atPath: target.path), "the link's target is untouched")
    }

    func testTheUninstallRemovesTheUpdatesRunFolders() throws {
        _ = try systemRoot()
        try installer(options()).run()
        let runs = MacUpdateRun.adminRoot(layout)
        try FileManager.default.createDirectory(at: runs.appendingPathComponent("20270115-080000-0a1b2c3d"), withIntermediateDirectories: true)
        FileManager.default.createFile(atPath: runs.appendingPathComponent("20270115-080000-0a1b2c3d/result.json").path, contents: Data("{}".utf8))
        let r = try uninstall(everything: false)
        XCTAssertTrue(r.ok, "\(r.failed)")
        XCTAssertFalse(FileManager.default.fileExists(atPath: runs.path))
    }
}
