// Keeping the house identity across a reinstall (S3-4, owner decision
// 2026-11-22): the pure rules both the uninstaller and Setup use, kept here
// so the tests can hold them.
//
// KeptName: the folders a keep-data uninstall leaves,
//   C:\ProgramData\Domovoi-kept-<yyyyMMdd-HHmmss> (helper Uninstall.KeepOrDropDisk).
// BackupShape: whether a file looks like a house identity backup
//   (domovoi/server_identity.py backup_document) before Setup copies it; the
//   key pair is checked in the distro, by the core's own code, before use.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text;
using System.Text.RegularExpressions;

namespace Domovoi.Windows
{
    // A brought-back disk (Setup's "use the kept data") whose import failed
    // (2026-12-08 security review): Setup run again must carry on from it,
    // and DomovoiHost must never set it aside for a fresh, empty house.
    public enum LeftDisk { Import, ImportInPlace, Refuse, SetAside }

    public static class KeptImport
    {
        // The job step: import in place when asked, or when the install
        // record says kept data was brought back and its disk is still
        // there, not imported yet (Setup run again, its kept folder gone).
        public static bool InPlace(bool asked, bool adopted, bool diskExists, bool imported)
        {
            return asked || Waiting(adopted, false, diskExists, imported);
        }

        // A brought-back disk waits in the distro folder for its import:
        // the install record says brought back (adopted), or, for a disk
        // the 1.5.0 Setup brought back (it wrote no adopted_kept), the job
        // Setup wrote last asked for an import in place (previousInPlace,
        // job.json: administrators write it); and the disk is there and
        // DomovoiHost has not recorded it imported. Setup run again then
        // carries on with that disk: imported in place, never set aside,
        // and no other kept folder is brought back over it (2026-12-08
        // security review, notes 1 and 3).
        public static bool Waiting(bool adopted, bool previousInPlace, bool diskExists, bool imported)
        {
            return (adopted || previousInPlace) && diskExists && !imported;
        }

        // adopted_kept goes once DomovoiHost has recorded the brought-back
        // disk imported (host-state.json's "imported", which it writes only
        // after wsl --import-in-place finished and WSL lists the distro):
        // from then on the disk is an imported house like any other, and a
        // later uninstall goes by that. Never before: while the import
        // hasn't finished, adopted_kept is what keeps the disk. adopt-kept
        // refuses when DomovoiHost had already recorded an import (KeptData),
        // so "imported" can't be a leftover from before the adoption.
        // The job step: a house identity backup is dropped whenever the disk
        // is imported in place (asked, or brought-back data waiting): that
        // disk keeps its own identity, the one its rooms trust, and the
        // backup's would replace it (2026-12-08 review of 262015c01: a
        // silent /identity= while an adopted disk waited passed both).
        public static bool DropRestore(bool restoreAsked, bool inPlace)
        {
            return restoreAsked && inPlace;
        }

        public static bool ClearAdopted(bool adopted, bool imported)
        {
            return adopted && imported;
        }

        // DomovoiHost's import with a disk already in the distro folder:
        // imported before, it is the household's (refuse); brought back
        // (the job, or the install record, says so; a record it can't read
        // counts as yes), it is imported in place or refused, never set
        // aside; only a disk of the fresh import itself, killed midway, is
        // set aside (and the uninstaller keeps that too).
        public static LeftDisk WithDisk(bool diskExists, bool importedBefore, bool importInPlace, bool keptDisk)
        {
            if (importInPlace && !importedBefore) return LeftDisk.ImportInPlace;
            if (!diskExists) return LeftDisk.Import;
            if (importedBefore || keptDisk) return LeftDisk.Refuse;
            return LeftDisk.SetAside;
        }
    }

    // A kept folder as KeptName.Order ranks it: its Rank and when its disk
    // was last written (UTC).
    public sealed class KeptFolder
    {
        public readonly string Path;
        public readonly int Rank;
        public readonly DateTime Written;

        public KeptFolder(string path, int rank, DateTime written)
        {
            Path = path;
            Rank = rank;
            Written = written;
        }
    }

    public static class KeptName
    {
        static readonly Regex Name = new Regex(@"^Domovoi-kept-(\d{8}-\d{6})\z");

        public static bool IsKept(string folderName)
        {
            return folderName != null && Name.IsMatch(folderName);
        }

        // kept.json in a kept folder: whether its disk is known to hold a
        // house (imported, or brought back) or may be a half-finished
        // import. A folder without it is from before 1.5.1, when only an
        // imported disk was ever kept: a house.
        public const string NoteName = "kept.json";

        // setAside: a disk DomovoiHost had set aside (ext4.vhdx.unregistered-*).
        public static string Note(bool household, string why, bool setAside)
        {
            var d = new Dictionary<string, object>();
            d["v"] = 1;
            d["household"] = household;
            d["set_aside"] = setAside;
            d["why"] = why;
            return Json.Serialize(d);
        }

        public static bool Household(string noteText)
        {
            return HouseholdRank(Rank(noteText));
        }

        // A rank (Rank) that is known to hold a house: Setup offers such a
        // folder as "the data kept from the last install", preselected; a
        // maybe only as a disk that may be a half-finished install, with
        // Start fresh still the choice (2026-12-08 security review, note 2).
        public static bool HouseholdRank(int rank)
        {
            return rank < 2;
        }

        // What is left in a kept folder after Setup took its disk: only
        // kept.json (any case), so the folder can go. Anything else, or
        // nothing at all (no note to delete), is not this.
        public static bool OnlyNote(string[] names)
        {
            return names != null && names.Length == 1 && string.Equals(names[0], NoteName, StringComparison.OrdinalIgnoreCase);
        }

        // 0: a house DomovoiHost had set aside (on a PC the old fault hit, the
        // brought-back house it set aside, which beats the empty house it
        // imported right after, whose folder is newer: 2026-12-08 review);
        // 1: a house (or a folder from before 1.5.1, or a note that can't be
        // read); 2: maybe a half-finished import.
        public static int Rank(string noteText)
        {
            if (noteText == null) return 1;
            Dictionary<string, object> d;
            try { d = Json.ParseObject(noteText); }
            catch (FormatException) { return 1; }
            if (Json.Bool(d, "household") == false) return 2;
            return Json.Bool(d, "set_aside") == true ? 0 : 1;
        }

        // The kept folders Setup offers, best first: by Rank (a set-aside
        // house, then a house, then a maybe), each newest first: never a
        // half-finished import ahead of an older real house. Newest by when
        // the disk was last written (KeptFolder.Written), not by the folder's
        // name: a name with a later time (a clock set wrong, a folder named
        // by hand) won over the newer house (2026-12-09 VM test). The name
        // only breaks a tie.
        public static List<string> Order(IEnumerable<KeptFolder> folders)
        {
            var byRank = new List<KeptFolder>[] { new List<KeptFolder>(), new List<KeptFolder>(), new List<KeptFolder>() };
            foreach (var f in folders) byRank[Math.Max(0, Math.Min(2, f.Rank))].Add(f);
            var all = new List<string>();
            foreach (var l in byRank)
            {
                l.Sort(delegate (KeptFolder a, KeptFolder b)
                {
                    int c = b.Written.CompareTo(a.Written);
                    return c != 0 ? c : string.CompareOrdinal(b.Path, a.Path);
                });
                foreach (var f in l) all.Add(f.Path);
            }
            return all;
        }

        // A kept disk's size for Setup's page: MB below 1 GB (a small disk
        // showed as "0.0 GB", 2026-12-09 VM test), else GB to one place.
        public static string SizeText(long bytes)
        {
            const double Mb = 1024.0 * 1024, Gb = Mb * 1024;
            if (bytes < 0) bytes = 0;
            if (bytes < Gb)
                return Math.Max(1L, bytes / (1024L * 1024)).ToString(CultureInfo.InvariantCulture) + " MB";
            return (bytes / Gb).ToString("0.0", CultureInfo.InvariantCulture) + " GB";
        }

        // "2026-11-22 21:05" for a time (local), as When gives a name's.
        public static string WhenText(DateTime local)
        {
            return local.ToString("yyyy-MM-dd HH:mm", CultureInfo.InvariantCulture);
        }

        // "2026-11-22 21:05" for a kept folder's name, or null.
        public static string When(string folderName)
        {
            if (folderName == null) return null;
            Match m = Name.Match(folderName);
            DateTime t;
            if (!m.Success || !DateTime.TryParseExact(m.Groups[1].Value, "yyyyMMdd-HHmmss", CultureInfo.InvariantCulture, DateTimeStyles.None, out t))
                return null;
            return t.ToString("yyyy-MM-dd HH:mm", CultureInfo.InvariantCulture);
        }
    }

    public static class BackupShape
    {
        public const string Kind = "domovoi-server-identity-backup";
        static readonly Regex B64 = new Regex(@"^[A-Za-z0-9+/]{42,44}={0,2}\z");

        // Null when the bytes look like a house identity backup; else why
        // not, in words that never repeat the file's contents.
        public static string Problem(byte[] raw)
        {
            if (raw == null || raw.Length == 0) return "that file is empty, not a house identity backup";
            if (raw.Length > 16 * 1024) return "that file is far too large to be a house identity backup";
            Dictionary<string, object> d;
            try { d = Json.ParseObject(new UTF8Encoding(false, true).GetString(raw)); }
            catch (Exception e)
            {
                if (e is OutOfMemoryException) throw;
                return "that file is not a house identity backup (it isn't JSON)";
            }
            if (d == null) return "that file is not a house identity backup (it isn't a JSON object)";
            string kind = Json.Str(d, "kind");
            if (kind == "satellite-server-fingerprint")
                return "that file is a room's record of its server (public only), not a house identity backup";
            if (kind != null && kind != Kind) return "that file is not a house identity backup (unknown kind)";
            if (Json.Str(d, "algorithm") != "ed25519") return "that file is not a house identity backup (wrong algorithm)";
            string priv = Json.Str(d, "private_key"), pub = Json.Str(d, "public_key"), fp = Json.Str(d, "fingerprint");
            if (priv == null || !B64.IsMatch(priv)) return "the backup's private key is missing or damaged";
            if (pub == null || !B64.IsMatch(pub)) return "the backup's public key is missing or damaged";
            if (fp == null || !fp.StartsWith("SHA256:", StringComparison.Ordinal)) return "the backup has no fingerprint";
            return null;
        }

        // The (public) fingerprint, for Setup to show; null if none.
        public static string Fingerprint(byte[] raw)
        {
            if (Problem(raw) != null) return null;
            return Json.Str(Json.ParseObject(Encoding.UTF8.GetString(raw)), "fingerprint");
        }
    }
}
