// The folders Setup makes and their access rules (PLAN 4.6).
//
// C:\ProgramData\Domovoi: SYSTEM and Administrators only (protected, so
// nothing inherits from ProgramData, where every user may create files),
// plus domovoi-svc where it needs it:
//   distro, wsl, backups, logs, host\out   Modify
//   host\in                                Read (the job, requests, downloads)
//   state                                  nothing (install.log)
// Household users get nothing here: the distro disk and the backups hold
// the server's identity key and secrets. Setup uses this folder only if it
// made it (a pre-existing one is refused, never re-permissioned), and the
// uninstaller deletes it only then.
//
// The media root: domovoi-svc may read and write everything inside it. On
// a root Setup makes, the household (Users) may too, and the root's own
// rules are its own (protected: nothing comes down from C:\Users\Public,
// which lets every signed-in account delete what is made in it): SYSTEM
// and Administrators full control; Users and domovoi-svc may list it and
// add files and folders to it, and change (Modify) everything inside it,
// but NOT rename or delete the root itself (security review round 7,
// R7-HOSTKIT-1). An existing folder only gets domovoi-svc added in the
// same shape; its other rules stay as they are. A system or program
// folder, a profile root or anything holding one is refused
// (MediaPaths.SystemProblem).
//
// This runs elevated over folders other accounts can rename or make (the
// media folder; C:\ProgramData), so it never follows a junction or
// symbolic link, and never checks a path and then uses it again by name:
// every folder is opened once, checked and changed through that handle
// (HeldFolder: not a link, the path asked for, held without delete sharing
// so it can't be renamed meanwhile), folders are made relative to their
// parent's held handle, and an empty folder is deleted through its own.
// Deletion of a tree removes links without entering them. Before a tree
// domovoi-svc could write is deleted, the account's processes are ended
// and the tree is made admin-only again (ResetForDelete).

using System;
using System.Collections.Generic;
using System.IO;
using System.Security.AccessControl;
using System.Security.Principal;
using Microsoft.Win32.SafeHandles;

namespace Domovoi.Windows.Helper
{
    static class Folders
    {
        static readonly SecurityIdentifier SystemSid = new SecurityIdentifier(WellKnownSidType.LocalSystemSid, null);
        static readonly SecurityIdentifier AdminsSid = new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null);
        public static readonly SecurityIdentifier UsersSid = new SecurityIdentifier(WellKnownSidType.BuiltinUsersSid, null);

        const InheritanceFlags Inherit = InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit;

        // What a folder is opened with to change its rules (and owner).
        const uint Acl = HeldFolder.ReadControl | HeldFolder.WriteDac;
        const uint AclOwner = Acl | HeldFolder.WriteOwner;

        // Only for places no other account can change (C:\ProgramData\Domovoi's
        // own folders) and for reporting; never as the check before a change.
        public static bool IsReparse(string path)
        {
            return (File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0;
        }

        // The folder at path, opened and checked through one handle
        // (HeldFolder.Open); null when it isn't there and make is false.
        public static SafeFileHandle Open(string path, uint access, bool make, DirectorySecurity atCreation, Action beforeCreate, out bool created)
        {
            return HeldFolder.Open(path, access, make, atCreation != null ? atCreation.GetSecurityDescriptorBinaryForm() : null, beforeCreate, out created);
        }

        // The same for C:\ProgramData\Domovoi, its folders and the kept
        // folders: held to ProgramData's own final path, so an
        // administrator's junction at or above C:\ProgramData is followed,
        // and anything at or below it is not.
        public static SafeFileHandle OpenAdmin(string path, uint access, bool make, DirectorySecurity atCreation, out bool created)
        {
            return HeldFolder.OpenUnder(HeldFolder.ProgramDataBase, path, access, make, atCreation != null ? atCreation.GetSecurityDescriptorBinaryForm() : null, null, out created);
        }

        // Rules only an administrator's folder has: protected (nothing
        // inherited from ProgramData, where every account may write), and
        // nobody but SYSTEM and Administrators allowed in.
        public static bool AdminOnly(DirectorySecurity s)
        {
            if (!s.AreAccessRulesProtected) return false;
            foreach (FileSystemAccessRule r in s.GetAccessRules(true, true, typeof(SecurityIdentifier)))
            {
                if (r.AccessControlType != AccessControlType.Allow) continue;
                var who = r.IdentityReference as SecurityIdentifier;
                if (who == null || !(who.Equals(SystemSid) || who.Equals(AdminsSid))) return false;
            }
            return true;
        }

        public static bool OwnerTrusted(SafeFileHandle h)
        {
            SecurityIdentifier owner = HeldFolder.Owner(h);
            return owner != null && (owner.Equals(SystemSid) || owner.Equals(AdminsSid));
        }

        static DirectorySecurity RootSecurity()
        {
            var s = new DirectorySecurity();
            s.SetOwner(AdminsSid);
            s.SetAccessRuleProtection(true, false);
            s.AddAccessRule(new FileSystemAccessRule(SystemSid, FileSystemRights.FullControl, Inherit, PropagationFlags.None, AccessControlType.Allow));
            s.AddAccessRule(new FileSystemAccessRule(AdminsSid, FileSystemRights.FullControl, Inherit, PropagationFlags.None, AccessControlType.Allow));
            return s;
        }

        // The root, made by Setup (ours: the install record says so), or
        // refused. Made with its rules in one step, then checked and set on
        // the same handle: a link or someone else's folder that appeared
        // in between is never used.
        static void EnsureRoot(bool ours, Action<string> say)
        {
            string root = Paths.ProgramData;
            bool created;
            SafeFileHandle h = OpenAdmin(root, AclOwner, ours, RootSecurity(), out created);
            if (h == null) throw new InvalidOperationException("internal: the install record must note " + root + " before Setup makes it");
            using (h)
            {
                if (!created && !ours)
                    throw new InvalidOperationException(root + " already exists and Domovoi Setup did not make it; Setup won't use or change a folder it didn't make. Move it away and run Setup again.");
                if (created) say("created " + root + " (SYSTEM and Administrators only)");
                if (!OwnerTrusted(h))
                    throw new InvalidOperationException(root + " is not owned by Administrators; Setup won't use it");
                HeldFolder.WriteSecurity(h, RootSecurity(), true);
            }
        }

        // The admin-only parts, before the account exists (the install log
        // lives in state\).
        public static void EnsureProgramDataBase(bool ours, Action<string> say)
        {
            EnsureRoot(ours, say);
            Sub(Paths.State, null, 0);
        }

        public static void EnsureProgramData(SecurityIdentifier svc, bool ours, Action<string> say)
        {
            EnsureRoot(ours, say);
            Sub(Paths.Distro, svc, FileSystemRights.Modify);
            Sub(Paths.Wsl, svc, FileSystemRights.Modify);
            Sub(Paths.Backups, svc, FileSystemRights.Modify);
            Sub(Paths.Logs, svc, FileSystemRights.Modify);
            Sub(Paths.State, null, 0);
            Sub(Paths.HostDir, null, 0);
            Sub(Paths.HostIn, svc, FileSystemRights.ReadAndExecute);
            Sub(Paths.HostOut, svc, FileSystemRights.Modify);
        }

        static void Sub(string path, SecurityIdentifier svc, FileSystemRights rights)
        {
            bool created;
            SafeFileHandle h = OpenAdmin(path, AclOwner, true, null, out created);
            if (h == null) throw new IOException(path + " could not be made");
            using (h)
            {
                var s = new DirectorySecurity();
                s.SetOwner(AdminsSid);
                s.SetAccessRuleProtection(false, false);
                if (svc != null)
                    s.AddAccessRule(new FileSystemAccessRule(svc, rights, Inherit, PropagationFlags.None, AccessControlType.Allow));
                HeldFolder.WriteSecurity(h, s, true);
            }
        }

        // Before deleting the tree: admin-only again, top down, skipping
        // links, so nothing the account could still write is left writable
        // while the elevated delete runs.
        public static void ResetForDelete(string sid, Action<string> say)
        {
            string root = Paths.ProgramData;
            bool created;
            using (SafeFileHandle h = OpenAdmin(root, AclOwner, false, null, out created))
            {
                if (h == null) return;
                HeldFolder.WriteSecurity(h, RootSecurity(), true);
            }
            if (sid == null) return;
            var account = new SecurityIdentifier(sid);
            foreach (string d in new[] { Paths.Distro, Paths.Wsl, Paths.Backups, Paths.Logs, Paths.State, Paths.HostDir, Paths.HostIn, Paths.HostOut })
            {
                SafeFileHandle h;
                try { h = OpenAdmin(d, Acl, false, null, out created); }
                catch (LinkFoundException) { continue; }
                if (h == null) continue;
                using (h)
                {
                    DirectorySecurity s = HeldFolder.ReadSecurity(h, false);
                    s.PurgeAccessRules(account);
                    HeldFolder.WriteSecurity(h, s, false);
                }
            }
            say("made " + root + " administrators-only before deleting it");
        }

        // A new folder only administrators and SYSTEM can open (for a kept
        // distro disk), made with those rules in one step (C:\ProgramData
        // lets every account make folders: one already there, or a link, is
        // refused).
        public static void CreateAdminOnly(string path) { CreateAdminOnlyUnder(HeldFolder.ProgramDataBase, path); }

        // The same under another trusted base (the tests' own folders).
        public static void CreateAdminOnlyUnder(string trustedBase, string path)
        {
            bool created;
            SafeFileHandle h = HeldFolder.OpenUnder(trustedBase, path, HeldFolder.ReadControl, true, RootSecurity().GetSecurityDescriptorBinaryForm(), null, out created);
            if (h == null) throw new IOException(path + " could not be made");
            using (h)
            {
                if (!created) throw new InvalidOperationException(path + " already exists");
                if (!OwnerTrusted(h)) throw new InvalidOperationException(path + " is not owned by Administrators");
            }
        }

        // -- media ------------------------------------------------------

        // The folders a media root may not be, be inside or hold, on this PC
        // (shared with DomovoiHost's move: common\MediaFolders.cs).
        public static SystemFolders SystemFoldersHere()
        {
            return MediaFolders.SystemFoldersHere();
        }

        public static void CheckMediaRoot(string root)
        {
            string why = MediaPaths.Problem(root);
            if (why != null) throw new ArgumentException("media folder: " + why);
            string p = MediaPaths.Normalize(root);
            var drive = new DriveInfo(p.Substring(0, 1));
            if (!drive.IsReady) throw new ArgumentException("media folder: drive " + drive.Name + " is not ready");
            if (drive.DriveType != DriveType.Fixed && drive.DriveType != DriveType.Removable)
                throw new ArgumentException("media folder: pick a folder on a local drive (" + drive.Name + " is " + drive.DriveType + ")");
            SystemFolders sys = SystemFoldersHere();
            why = MediaPaths.SystemProblem(p, sys);
            // Its long, final name too: a short name or a different case
            // must not slip past the list (security review 2026-11-11).
            string canonical = MediaFolders.Canonical(p);
            if (why == null) why = MediaFolders.ShortNameProblem(p, canonical);
            if (why == null && !string.Equals(canonical, p, StringComparison.OrdinalIgnoreCase))
                why = MediaPaths.Problem(canonical) != null ? canonical + " is not a folder on a drive of this PC" : MediaPaths.SystemProblem(canonical, sys);
            if (why != null) throw new ArgumentException("media folder: " + why);
            // The folder, or the nearest part of its path that exists, must
            // be a real folder, not a link to somewhere else. (A first,
            // friendly answer for Setup's page; EnsureMediaFolder checks
            // again on the handle it changes.)
            for (string d = p; d != null && d.Length > 3; d = Path.GetDirectoryName(d))
            {
                if (!Directory.Exists(d)) continue;
                if (IsReparse(d)) throw new ArgumentException("media folder: " + d + " is a link (junction or symbolic link); pick the real folder");
            }
        }

        // An account's rules on a media root: list it and add files and
        // folders to it (not rename or delete it), and Modify on everything
        // inside it (inherit-only).
        static void AddRootRules(DirectorySecurity s, SecurityIdentifier who)
        {
            s.AddAccessRule(new FileSystemAccessRule(who, FileSystemRights.ReadAndExecute | FileSystemRights.Write, InheritanceFlags.None, PropagationFlags.None, AccessControlType.Allow));
            s.AddAccessRule(new FileSystemAccessRule(who, FileSystemRights.Modify, Inherit, PropagationFlags.InheritOnly, AccessControlType.Allow));
        }

        // The rules of a media root Setup makes (see the top of this file).
        static void SetMadeRootRules(DirectorySecurity s, SecurityIdentifier svc)
        {
            s.SetAccessRuleProtection(true, false);
            s.PurgeAccessRules(UsersSid);
            s.PurgeAccessRules(svc);
            s.AddAccessRule(new FileSystemAccessRule(SystemSid, FileSystemRights.FullControl, Inherit, PropagationFlags.None, AccessControlType.Allow));
            s.AddAccessRule(new FileSystemAccessRule(AdminsSid, FileSystemRights.FullControl, Inherit, PropagationFlags.None, AccessControlType.Allow));
            AddRootRules(s, UsersSid);
            AddRootRules(s, svc);
        }

        public static DirectorySecurity MadeRootSecurity(SecurityIdentifier svc)
        {
            var s = new DirectorySecurity();
            SetMadeRootRules(s, svc);
            return s;
        }

        // One media folder: made if missing, domovoi-svc allowed to read and
        // write it; a root Setup made gets the rules at the top of this file,
        // which also brings a root made by an older Setup (Users: Modify on
        // the root itself) up to them at the next repair. The install record
        // notes each change before it happens (save). Everything goes
        // through one handle (HeldFolder).
        public static void EnsureMediaFolder(string path, SecurityIdentifier svc, bool isRoot, Ledger ledger, Action save, Action<string> say)
        {
            MediaFolderRecord rec = ledger.MediaFor(path);
            if (rec == null)
            {
                rec = new MediaFolderRecord();
                rec.Path = path;
                ledger.Media.Add(rec);
            }
            bool noted = false;
            Action beforeCreate = delegate
            {
                if (!rec.Created) { rec.Created = true; noted = true; save(); }
            };
            bool created = false;
            SafeFileHandle h;
            try { h = Open(path, Acl, true, isRoot ? MadeRootSecurity(svc) : null, beforeCreate, out created); }
            finally
            {
                // Someone else's folder (or link) took the name in between:
                // not Setup's, so never removed as Setup's at uninstall.
                if (noted && !created) { rec.Created = false; save(); }
            }
            if (h == null) throw new IOException(path + " could not be made");
            using (h)
            {
                if (created) say("created " + path);
                if (!rec.AddedSids.Contains(svc.Value)) { rec.AddedSids.Add(svc.Value); save(); }
                DirectorySecurity s = HeldFolder.ReadSecurity(h, false);
                string before = s.GetSecurityDescriptorSddlForm(AccessControlSections.Access);
                if (isRoot && rec.Created) SetMadeRootRules(s, svc);
                else if (isRoot) { s.PurgeAccessRules(svc); AddRootRules(s, svc); }
                else s.AddAccessRule(new FileSystemAccessRule(svc, FileSystemRights.Modify, Inherit, PropagationFlags.None, AccessControlType.Allow));
                // Unchanged (a repair): not written again, so Windows doesn't
                // walk the whole library re-applying the same rules.
                if (s.GetSecurityDescriptorSddlForm(AccessControlSections.Access) != before) HeldFolder.WriteSecurity(h, s, false);
            }
            say("allowed " + Paths.AccountName + " to read and write " + path + (rec.Created && isRoot ? " (and the household, Users; nobody but administrators may rename or delete the folder itself)" : ""));
        }

        // Setup's rules off a media folder; a link, at the path or above it,
        // is skipped (its target is not Setup's to change).
        public static string RemoveAccess(string path, IEnumerable<string> sids, Action<string> say)
        {
            SafeFileHandle h;
            bool created;
            try { h = Open(path, Acl, false, null, null, out created); }
            catch (LinkFoundException) { say("left " + path + " alone (it is now a link, or inside one, not the folder Setup changed)"); return null; }
            if (h == null) return null;
            using (h)
            {
                DirectorySecurity s = HeldFolder.ReadSecurity(h, false);
                string before = s.GetSecurityDescriptorSddlForm(AccessControlSections.Access);
                foreach (string sid in sids) s.PurgeAccessRules(new SecurityIdentifier(sid));
                if (s.GetSecurityDescriptorSddlForm(AccessControlSections.Access) != before) HeldFolder.WriteSecurity(h, s, false);
            }
            say("removed Setup's access rule from " + path);
            return null;
        }

        // Only an empty folder goes; anything inside it, even a hidden
        // desktop.ini, keeps it. Deleted through its own checked handle.
        public static bool RemoveIfEmpty(string path, Action<string> say)
        {
            SafeFileHandle h;
            bool created;
            try { h = Open(path, HeldFolder.Delete, false, null, null, out created); }
            catch (LinkFoundException) { say("kept " + path + " (a link, or inside one, not a folder Setup made)"); return false; }
            if (h == null) return true;
            using (h)
            {
                if (!HeldFolder.DeleteIfEmpty(h)) { say("kept " + path + " (it has files in it)"); return false; }
            }
            say("removed the empty folder " + path);
            return true;
        }

        // Deletes a tree without following links: a junction or symbolic
        // link inside it is removed as a link, never entered.
        public static void DeleteTree(string path)
        {
            if (!Directory.Exists(path)) return;
            var info = new DirectoryInfo(path);
            if ((info.Attributes & FileAttributes.ReparsePoint) != 0)
            {
                Directory.Delete(path, false);
                return;
            }
            foreach (var entry in info.EnumerateFileSystemInfos())
            {
                if ((entry.Attributes & FileAttributes.Directory) != 0)
                {
                    if ((entry.Attributes & FileAttributes.ReparsePoint) != 0) Directory.Delete(entry.FullName, false);
                    else DeleteTree(entry.FullName);
                }
                else
                {
                    if ((entry.Attributes & FileAttributes.ReadOnly) != 0) entry.Attributes &= ~FileAttributes.ReadOnly;
                    File.Delete(entry.FullName);
                }
            }
            Directory.Delete(path, false);
        }
    }
}
