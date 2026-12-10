// C:\ProgramData\Domovoi\state\install.json: the installer's answers and
// what it changed on this PC, written as it goes (PLAN 4.3: no state lives
// only in memory). The uninstaller reads it together with what it finds,
// so it can undo a finished install, a half-finished one, or none.

using System;
using System.Collections.Generic;

namespace Domovoi.Windows
{
    public sealed class MediaFolderRecord
    {
        public string Path;
        // Setup made the folder (so it may remove it again, if empty).
        public bool Created;
        // SIDs Setup added an access rule for (removed again on uninstall).
        public List<string> AddedSids = new List<string>();
    }

    public sealed class Ledger
    {
        public string Internet;
        // "Include AI chat and questions?": true unless the household said
        // No (a record from before the question has none: Yes, as then).
        // Once Domovoi is up, what provision.sh reported ("ai" in its final
        // line), not what was clicked (Steps.RecordAi).
        public bool IncludeAi = true;
        // This run's Yes came from this record alone, untouched (Setup
        // could not read the household's own value): provision.sh is given
        // neither option and keeps what domovoi/.env says
        // (ProvisionOptions.KeepAi).
        public bool AiKeep;
        public string MediaRoot;
        public string Commit;
        public string AccountSid;
        public bool AccountCreated;
        public bool UserListKeyCreated;
        public bool SpecialAccountsKeyCreated;
        public List<string> Rights = new List<string>();
        public bool ServiceCreated;
        public bool ProgramDataCreated;
        public List<string> FirewallRules = new List<string>();
        public string FirewallSubnet;
        public List<MediaFolderRecord> Media = new List<MediaFolderRecord>();
        public int JobGeneration;
        public int JobAttempt;
        // Uninstall runs so far (UninstallRunner.MaxRuns).
        public int UninstallRuns;
        // Setup brought kept data back into this install (adopt-kept,
        // S3-4): the distro's disk is the household's, imported or not
        // (2026-12-07 VM test: an import that failed after the adoption
        // left it unrecorded, and an uninstall deleted it). Set before the
        // disk moves (or when Setup run again carries on from a disk the
        // 1.5.0 Setup brought back: KeptImport.Waiting); cleared once
        // DomovoiHost has recorded the disk imported (KeptImport.ClearAdopted).
        public bool AdoptedKept;
        // When (UTC, yyyyMMddHHmmss, the form of DomovoiHost's set-aside
        // names) AdoptedKept was set: only a disk set aside after it can be
        // the brought-back house (UninstallDisk.SetAsideHouse). Null in a
        // record from before it, or with AdoptedKept false.
        public string AdoptedAt;
        public string Updated;

        public MediaFolderRecord MediaFor(string path)
        {
            foreach (var m in Media)
                if (string.Equals(m.Path, path, StringComparison.OrdinalIgnoreCase)) return m;
            return null;
        }

        public Dictionary<string, object> ToJson()
        {
            var d = new Dictionary<string, object>();
            d["v"] = 1;
            d["internet"] = Internet;
            d["include_ai"] = IncludeAi;
            d["ai_keep"] = AiKeep;
            d["media_root"] = MediaRoot;
            d["commit"] = Commit;
            d["account_sid"] = AccountSid;
            d["account_created"] = AccountCreated;
            d["userlist_key_created"] = UserListKeyCreated;
            d["specialaccounts_key_created"] = SpecialAccountsKeyCreated;
            d["rights"] = Rights.ToArray();
            d["service_created"] = ServiceCreated;
            d["programdata_created"] = ProgramDataCreated;
            d["firewall_rules"] = FirewallRules.ToArray();
            d["firewall_subnet"] = FirewallSubnet;
            var media = new List<object>();
            foreach (var m in Media)
            {
                var md = new Dictionary<string, object>();
                md["path"] = m.Path;
                md["created"] = m.Created;
                md["added_sids"] = m.AddedSids.ToArray();
                media.Add(md);
            }
            d["media"] = media.ToArray();
            d["job_generation"] = JobGeneration;
            d["job_attempt"] = JobAttempt;
            d["uninstall_runs"] = UninstallRuns;
            d["adopted_kept"] = AdoptedKept;
            d["adopted_at"] = AdoptedAt;
            d["updated"] = Updated;
            return d;
        }

        // For DomovoiHost (the install record is readable by everyone): true
        // unless the record reads cleanly and says nothing was brought back;
        // a record that is missing or can't be read counts as brought back
        // (KeptImport: when in doubt, never replace a disk).
        public static bool RecordSaysAdoptedKept()
        {
            try
            {
                using (var hklm = Microsoft.Win32.RegistryKey.OpenBaseKey(Microsoft.Win32.RegistryHive.LocalMachine, Microsoft.Win32.RegistryView.Registry64))
                using (var k = hklm.OpenSubKey(Paths.RecordKey))
                {
                    string text = k == null ? null : k.GetValue(Paths.RecordValue) as string;
                    if (text == null) return true;
                    return FromJson(Json.ParseObject(text)).AdoptedKept;
                }
            }
            catch (FormatException) { return true; }
            catch (System.Security.SecurityException) { return true; }
            catch (UnauthorizedAccessException) { return true; }
            catch (System.IO.IOException) { return true; }
        }

        public static Ledger FromJson(Dictionary<string, object> d)
        {
            if (Json.Int(d, "v") != 1) throw new FormatException("install.json: unknown version");
            var l = new Ledger();
            l.Internet = Json.Str(d, "internet");
            l.IncludeAi = Json.Bool(d, "include_ai") ?? true;
            l.AiKeep = Json.Bool(d, "ai_keep") ?? false;
            l.MediaRoot = Json.Str(d, "media_root");
            l.Commit = Json.Str(d, "commit");
            l.AccountSid = Json.Str(d, "account_sid");
            l.AccountCreated = Json.Bool(d, "account_created") ?? false;
            l.UserListKeyCreated = Json.Bool(d, "userlist_key_created") ?? false;
            l.SpecialAccountsKeyCreated = Json.Bool(d, "specialaccounts_key_created") ?? false;
            l.Rights = Json.StrList(d, "rights") ?? new List<string>();
            l.ServiceCreated = Json.Bool(d, "service_created") ?? false;
            l.ProgramDataCreated = Json.Bool(d, "programdata_created") ?? false;
            l.FirewallRules = Json.StrList(d, "firewall_rules") ?? new List<string>();
            l.FirewallSubnet = Json.Str(d, "firewall_subnet");
            var media = Json.ObjList(d, "media");
            if (media != null)
            {
                foreach (var md in media)
                {
                    var m = new MediaFolderRecord();
                    m.Path = Json.Str(md, "path");
                    m.Created = Json.Bool(md, "created") ?? false;
                    m.AddedSids = Json.StrList(md, "added_sids") ?? new List<string>();
                    if (!string.IsNullOrEmpty(m.Path)) l.Media.Add(m);
                }
            }
            l.JobGeneration = Json.Int(d, "job_generation") ?? 0;
            l.JobAttempt = Json.Int(d, "job_attempt") ?? 0;
            l.UninstallRuns = Json.Int(d, "uninstall_runs") ?? 0;
            l.AdoptedKept = Json.Bool(d, "adopted_kept") ?? false;
            l.AdoptedAt = Json.Str(d, "adopted_at");
            l.Updated = Json.Str(d, "updated");
            return l;
        }
    }
}
