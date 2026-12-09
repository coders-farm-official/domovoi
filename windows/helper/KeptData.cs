// What a keep-data uninstall kept, and the house identity backup (S3-4,
// owner decision 2026-11-22: keep the house identity across a reinstall).
//
//   kept-data              read-only: the best C:\ProgramData\Domovoi-kept-<time>
//                          that holds a distro disk (kept_dir=, kept_size=,
//                          kept_when=, and kept_household=yes|no: known to
//                          hold a house, or maybe a half-finished install),
//                          for Setup's "use the kept data" choice; carry_on=yes
//                          and no folder when data brought back earlier still
//                          waits in the distro folder (Setup carries on with
//                          that instead), with a kept_left= line for each kept
//                          folder it leaves as it is
//   adopt-kept --dir DIR   move that disk back into C:\ProgramData\Domovoi\distro
//                          (after the account step made the folder), its access
//                          rules reset to the folder's, so DomovoiHost imports
//                          it in place (job --import-in-place)
//
// Only a folder named like the uninstaller's, directly in ProgramData, owned
// by Administrators or SYSTEM and not a link, is ever used: a household user
// can't hand Setup a disk of their own making.
//
// ReadBackup checks that a house identity backup file is plausibly one
// (size, JSON with the key fields) before Setup copies it into host\in; the
// key pair itself is checked in the distro by the service user's python
// (provision.sh --restore-identity), which refuses anything that isn't a
// working key. Neither the file nor its contents are ever logged.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using Microsoft.Win32.SafeHandles;

namespace Domovoi.Windows.Helper
{
    static class KeptData
    {
        const string DiskName = "ext4.vhdx";
        public const int BackupMaxBytes = 16 * 1024;

        // On the held handle: owned by Administrators or SYSTEM AND closed to
        // everyone else (protected rules, only SYSTEM and Administrators
        // allowed), as the uninstaller makes it. Owner alone isn't enough:
        // an administrator's program can make an Administrators-owned folder
        // in ProgramData that inherits ProgramData's "Users may add files"
        // (security review round 7).
        static bool Trusted(SafeFileHandle h)
        {
            return Folders.OwnerTrusted(h) && Folders.AdminOnly(HeldFolder.ReadSecurity(h, false));
        }

        static bool Trusted(string dir)
        {
            bool created;
            try
            {
                using (SafeFileHandle h = Folders.OpenAdmin(dir, HeldFolder.ReadControl, false, null, out created))
                    return h != null && Trusted(h);
            }
            catch (InvalidOperationException) { return false; }
            catch (System.ComponentModel.Win32Exception) { return false; }
        }

        // The disk out of the held kept folder into the held distro folder:
        // opened relative to the one (a plain file with one name, not a link)
        // and renamed relative to the other, never looked up by path.
        public static void MoveDisk(SafeFileHandle kept, SafeFileHandle distro, string keptPath)
        {
            using (SafeFileHandle f = HeldFolder.OpenFileIn(kept, DiskName))
            {
                if (f == null) throw new InvalidOperationException(Path.Combine(keptPath, DiskName) + " is gone");
                HeldFolder.MoveInto(f, distro, DiskName);
            }
        }

        // The kept folders, best first (KeptName.Order).
        public static List<string> Candidates()
        {
            Dictionary<string, int> ranks;
            return Candidates(out ranks);
        }

        // ranks: each folder's KeptName.Rank.
        public static List<string> Candidates(out Dictionary<string, int> ranks)
        {
            ranks = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);
            var found = new List<string>();
            string parent = Path.GetDirectoryName(Paths.ProgramData);
            string prefix = Path.GetFileName(Paths.KeptPrefix);
            if (!Directory.Exists(parent)) return found;
            foreach (string d in Directory.GetDirectories(parent, prefix + "*"))
            {
                try
                {
                    string disk = Path.Combine(d, DiskName);
                    if (KeptName.IsKept(Path.GetFileName(d)) && Trusted(d) && File.Exists(disk)
                        && (File.GetAttributes(disk) & FileAttributes.ReparsePoint) == 0)
                        found.Add(d);
                }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
            // A set-aside house, then a house, then a maybe (KeptName.Order),
            // each newest first by its disk's last write, not the folder's name.
            var ranked = new List<KeptFolder>();
            foreach (string d in found)
            {
                int rank = KeptName.Rank(ReadNote(d));
                ranks[d] = rank;
                ranked.Add(new KeptFolder(d, rank, Written(d)));
            }
            return KeptName.Order(ranked);
        }

        // When a kept folder's disk was last written (UTC): the house's last
        // use before its uninstall. DateTime.MinValue if it can't be read
        // (the folder then goes last in its rank).
        static DateTime Written(string dir)
        {
            try { return File.GetLastWriteTimeUtc(Path.Combine(dir, DiskName)); }
            catch (IOException) { return DateTime.MinValue; }
            catch (UnauthorizedAccessException) { return DateTime.MinValue; }
        }

        // kept.json of a kept folder (admin-only, checked above), or null.
        static string ReadNote(string dir)
        {
            try
            {
                string p = Path.Combine(dir, KeptName.NoteName);
                if (!File.Exists(p) || (File.GetAttributes(p) & FileAttributes.ReparsePoint) != 0) return null;
                if (new FileInfo(p).Length > 4096) return null;
                return File.ReadAllText(p, Encoding.UTF8);
            }
            catch (IOException) { return null; }
            catch (UnauthorizedAccessException) { return null; }
        }

        // The install record, or null when there is none or it can't be read.
        static Ledger RecordOrNull()
        {
            try { return Steps.LoadLedger(); }
            catch (FormatException) { return null; }
        }

        public static void Find(Output o)
        {
            Dictionary<string, int> ranks;
            List<string> all = Candidates(out ranks);
            o.Kv("kept_count", Inv.S(all.Count));
            // Data brought back earlier still waits in the distro folder
            // (its import failed): Setup carries on with it, and offers no
            // kept folder to bring back over it (adopt-kept would refuse;
            // 2026-12-08 security review, note 3).
            bool waiting = Steps.KeptWaiting(RecordOrNull());
            o.Kv("carry_on", waiting ? "yes" : "no");
            // Each kept folder Setup leaves as it is while it carries on, for
            // its log (adopt-kept, which says so, doesn't run then: 2026-12-09
            // VM test).
            if (waiting)
                foreach (string other in all) o.Kv("kept_left", other);
            if (waiting || all.Count == 0) return;
            string d = all[0];
            FileInfo disk = new FileInfo(Path.Combine(d, DiskName));
            o.Kv("kept_dir", d);
            o.Kv("kept_size", KeptName.SizeText(disk.Length));
            // When its disk was last written (what ranks it), the name's time
            // if that can't be read.
            DateTime written = Written(d);
            o.Kv("kept_when", written > DateTime.MinValue ? KeptName.WhenText(written.ToLocalTime()) : (KeptName.When(Path.GetFileName(d)) ?? ""));
            // A known house, or maybe a half-finished install (kept.json
            // household:false): Setup words and preselects them differently.
            o.Kv("kept_household", KeptName.HouseholdRank(ranks[d]) ? "yes" : "no");
        }

        public static void Adopt(Output o, string dir)
        {
            string full = Path.GetFullPath(dir).TrimEnd('\\');
            // Setup run again while the data it brought back last time still
            // waits for its import: carry on with that disk (the job step
            // imports it in place), whatever kept folder was asked for, and
            // leave that folder as it is. A silent Setup that picked another
            // kept folder used to stop here every time (2026-12-08 security
            // review, note 3).
            if (File.Exists(Paths.DistroDisk) && Steps.KeptWaiting(RecordOrNull()))
            {
                o.Kv("carry_on", "yes");
                o.Say("the data brought back last time is still waiting in " + Paths.Distro + ": Setup carries on with it (DomovoiHost imports it in place) and leaves " + full + " as it is");
                return;
            }
            if (!Candidates().Exists(c => string.Equals(c, full, StringComparison.OrdinalIgnoreCase)))
                throw new InvalidOperationException(full + " is not a folder of Domovoi's kept data (" + Paths.KeptPrefix + "<time>, made by the uninstaller)");
            if (File.Exists(Paths.DistroDisk))
                throw new InvalidOperationException(Paths.DistroDisk + " is already there; Setup won't replace a disk");
            // DomovoiHost recorded an import here, yet its disk is gone:
            // something is off, and it would refuse a disk brought back now
            // anyway. Refused before anything moves, so "imported" can never
            // be a leftover from before an adoption (KeptImport.ClearAdopted).
            if (Steps.HostImported())
                throw new InvalidOperationException("DomovoiHost recorded an import in " + Paths.Distro + ", but its disk isn't there; Setup won't bring kept data back over it (see docs/WINDOWS_HOST.md)");
            // Recorded before the disk moves, in the install record (admin-
            // written, outside the folders the hidden account can change):
            // from now on the uninstaller keeps this disk, whether or not
            // the import ever finishes (UninstallDisk.Decide).
            Ledger l = Steps.LoadLedger();
            if (l == null) throw new InvalidOperationException("no install record yet (the prepare step makes it)");
            l.AdoptedKept = true;
            l.AdoptedAt = DateTime.UtcNow.ToString(UninstallDisk.TimeFormat, CultureInfo.InvariantCulture);
            Steps.SaveLedger(l);
            o.LogOnly("recorded in the install record: this install brings back kept data (adopted_kept)");
            // Every account may make folders in ProgramData: the kept folder
            // is checked again on one held handle (no link, the path asked
            // for, Administrators' own and closed to everyone else), and the
            // disk is opened and moved relative to the held folders, so
            // nothing can be swapped in between (security review round 7).
            bool created;
            using (SafeFileHandle kept = Folders.OpenAdmin(full, HeldFolder.ReadControl | HeldFolder.Delete, false, null, out created))
            {
                if (kept == null) throw new InvalidOperationException(full + " is gone");
                if (!Trusted(kept)) throw new InvalidOperationException(full + " is not an administrators-only folder; Setup won't take a disk from it");
                using (SafeFileHandle distro = Folders.OpenAdmin(Paths.Distro, 0, false, null, out created))
                {
                    if (distro == null) throw new InvalidOperationException(Paths.Distro + " isn't ready (the account step makes it)");
                    MoveDisk(kept, distro, full);
                }
                // The folder Setup just took the disk from, emptied: its
                // kept.json alone is left, which says nothing any more. It
                // goes (opened in the held folder, a plain file, never by
                // path), then the folder. Anything else in it: both stay.
                try
                {
                    if (KeptName.OnlyNote(HeldFolder.ListNames(kept).ToArray()))
                        using (SafeFileHandle note = HeldFolder.OpenFileIn(kept, KeptName.NoteName))
                            if (note != null) HeldFolder.DeleteOnClose(note);
                    if (HeldFolder.DeleteIfEmpty(kept)) o.Say("removed the emptied kept folder " + full);
                }
                catch (System.ComponentModel.Win32Exception e) { o.LogOnly("left the kept folder " + full + ": " + e.Message); }
                catch (IOException e) { o.LogOnly("left the kept folder " + full + ": " + e.Message); }
                catch (InvalidOperationException e) { o.LogOnly("left the kept folder " + full + ": " + e.Message); }
            }
            // The disk kept the rules it had in the kept folder (moves keep a
            // file's security): give it the distro folder's, which let the
            // new domovoi-svc use it.
            var fs = new FileSecurity();
            fs.SetOwner(new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null));
            fs.SetAccessRuleProtection(false, false);
            File.SetAccessControl(Paths.DistroDisk, fs);
            o.Say("moved the kept disk from " + full + " back into " + Paths.Distro + " (DomovoiHost imports it in place)");
        }

        // The backup's bytes, if it is plausibly a house identity backup.
        public static byte[] ReadBackup(string path)
        {
            var fi = new FileInfo(path);
            if (!fi.Exists) throw new InvalidOperationException("the house identity backup " + path + " isn't there");
            if ((fi.Attributes & FileAttributes.ReparsePoint) != 0) throw new InvalidOperationException("the house identity backup is a link; give the file itself");
            if (fi.Length > BackupMaxBytes) throw new InvalidOperationException("that file is far too large to be a house identity backup");
            byte[] raw = File.ReadAllBytes(path);
            string why = BackupShape.Problem(raw);
            if (why != null) throw new InvalidOperationException(why);
            return raw;
        }
    }
}
