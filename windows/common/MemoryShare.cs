// "Domovoi may use up to X GB of your Y GB": the memory step of Setup and
// the tray's "Memory: using A of B GB - change" (1.6.0; docs/WINDOWS_HOST.md,
// "How much of this PC Domovoi may use"). Everything here is pure: the
// words, the slider's range, and memory.json, which DomovoiHost writes for
// the tray.
//
// What the limit is. memory= in the .wslconfig of Domovoi's hidden account
// (WslConfig.cs, HardwareLimits.cs). A .wslconfig is per Windows user and
// applies to every distro of that user, because they all share that user's
// one WSL virtual machine. Domovoi's account has one distro (domovoi), so
// the limit is Domovoi's alone: the household's own distros and Docker
// Desktop read their own user's .wslconfig and run in their own VM. Each
// VM is a separate VmmemWSL process in Task Manager, and they all share
// the PC's memory.
//
// Where a change goes. The tray runs as the household's user and can't
// write the hidden account's files: "change" runs Setup's helper elevated
// (Windows asks an administrator first), which asks DomovoiHost
// (host\in\req-<id>.json, verb "memory"); DomovoiHost keeps it as the
// household's choice (host-state.json "limits", as the dashboard's) and
// writes .wslconfig. A restart, only when the person confirms it, is
// DomovoiHost's own restart of Domovoi's Linux system (Host.RestartLinux):
// never `wsl --shutdown` from the household's account, which would stop
// every one of their distros.
//
// The newest choice wins. The dashboard's request.json stays in the distro
// after DomovoiHost has taken it; a choice made here later must not be
// undone by it at the next poll, so DomovoiHost takes a dashboard request
// only when it was written after the last choice made on Windows
// (NewerThanWindowsChoice).

using System;
using System.Collections.Generic;
using System.Globalization;

namespace Domovoi.Windows
{
    // host\out\memory.json: what the tray shows.
    public sealed class MemoryReport
    {
        public int RamGb;
        public int MinGb;
        public int MaxGb;
        // The installer's share (the job's .wslconfig) and the limit in the
        // .wslconfig now (the household's choice, or that share).
        public int DefaultGb;
        public int CapGb;
        // Inside the VM now: MemTotal (what the VM runs with) and MemTotal -
        // MemFree (what it holds: programs, AI models and file cache, about
        // what Task Manager shows for VmmemWSL). null: Domovoi isn't up.
        public int? RunningMib;
        public int? InUseMib;
        public string WrittenAt;

        public bool RestartNeeded
        {
            get { return RunningMib.HasValue && !MemoryShare.Matches(CapGb, RunningMib.Value / 1024.0); }
        }

        public Dictionary<string, object> ToJson()
        {
            var d = new Dictionary<string, object>();
            d["v"] = 1;
            d["ram_gb"] = RamGb;
            d["min_gb"] = MinGb;
            d["max_gb"] = MaxGb;
            d["default_gb"] = DefaultGb;
            d["cap_gb"] = CapGb;
            d["running_mib"] = RunningMib.HasValue ? (object)RunningMib.Value : null;
            d["in_use_mib"] = InUseMib.HasValue ? (object)InUseMib.Value : null;
            d["written_at"] = WrittenAt;
            return d;
        }

        // FormatException for anything that isn't the shape above, with
        // sane numbers: the tray shows what it reads.
        public static MemoryReport FromJson(Dictionary<string, object> d)
        {
            if (d == null || Json.Int(d, "v") != 1) throw new FormatException("memory.json: unknown version");
            var r = new MemoryReport();
            r.RamGb = Need(d, "ram_gb", 1, 4096);
            r.MinGb = Need(d, "min_gb", 1, 4096);
            r.MaxGb = Need(d, "max_gb", r.MinGb, 4096);
            r.DefaultGb = Need(d, "default_gb", 1, 4096);
            r.CapGb = Need(d, "cap_gb", 1, 4096);
            r.RunningMib = Json.Int(d, "running_mib");
            r.InUseMib = Json.Int(d, "in_use_mib");
            if (r.RunningMib.HasValue && (r.RunningMib.Value < 1 || r.RunningMib.Value > 4096 * 1024)) throw new FormatException("memory.json: running_mib");
            if (r.InUseMib.HasValue && (r.InUseMib.Value < 0 || r.InUseMib.Value > 4096 * 1024)) throw new FormatException("memory.json: in_use_mib");
            r.WrittenAt = Json.Str(d, "written_at");
            return r;
        }

        static int Need(Dictionary<string, object> d, string key, int lo, int hi)
        {
            int? v = Json.Int(d, key);
            if (v == null || v.Value < lo || v.Value > hi) throw new FormatException("memory.json: " + key);
            return v.Value;
        }

        public DateTime? WrittenUtc
        {
            get
            {
                DateTime t;
                if (WrittenAt != null && DateTime.TryParseExact(WrittenAt, "yyyy-MM-ddTHH:mm:ssZ", CultureInfo.InvariantCulture,
                        DateTimeStyles.AdjustToUniversal | DateTimeStyles.AssumeUniversal, out t))
                    return DateTime.SpecifyKind(t, DateTimeKind.Utc);
                return null;
            }
        }
    }

    // What /proc/meminfo says, in MiB.
    public sealed class MemInfo
    {
        public int TotalMib;
        public int FreeMib;
        public int InUseMib { get { return Math.Max(0, TotalMib - FreeMib); } }
    }

    public static class MemoryShare
    {
        public const string TrayFile = "memory.json";
        // Task Manager's name for a WSL virtual machine's memory.
        public const string VmProcess = "VmmemWSL";
        // The host's request verb (helper "memory", Host.AnswerMemory).
        public const string Verb = "memory";
        // Under this the dashboard warns too (domovoi/host_limits.py WARN_BELOW_GB).
        public const int WarnBelowGb = 16;
        // Wake-word training (domovoi/host_limits.py TRAINING_GB).
        public const int TrainingGb = 24;
        // The AI models answer one request at a time under 24 GB, two from
        // 24, three from 48 (docs/WINDOWS_HOST.md, "How many answers at once").
        public const int TwoAnswersGb = 24;
        public const int ThreeAnswersGb = 48;
        // The tray shows "using A" only from a report this recent.
        public static readonly TimeSpan FreshFor = TimeSpan.FromMinutes(3);
        public const int MaxReportBytes = 2048;

        // The slider's range: 8 GB to the PC's memory minus 4 GB, counted
        // from what Windows can use (HardwareLimits.Bounds, as the dashboard
        // and DomovoiHost count it). On a PC of 12 GB or less it is 8 to 8.
        public static LimitsBounds Bounds(long installedBytes, long usableBytes)
        {
            return HardwareLimits.Bounds(installedBytes, usableBytes, 1);
        }

        public static int Clamp(int gb, LimitsBounds b)
        {
            if (gb < b.MemoryMin) return b.MemoryMin;
            if (gb > b.MemoryMax) return b.MemoryMax;
            return gb;
        }

        // -- the words (Setup's page mirrors them: test_windows_installer.py) --

        public static string Headline(int capGb, int ramGb)
        {
            return "Domovoi may use up to " + Inv.S(capGb) + " GB of your " + Inv.S(ramGb) + " GB of memory.";
        }

        public const string WhatItIs = "Domovoi's Linux system runs in a virtual machine on this PC. This is the most memory that machine may take. The limit isn't taken up front: Domovoi grows toward it only while it needs to, and gives memory back. At rest it usually uses much less: the AI models (about 6 to 9 GB) are loaded only while your household talks to it.";

        public const string Cost = "A lower limit leaves more memory for the rest of this PC. What it costs: Domovoi may answer more slowly, it answers fewer requests at once, and larger AI models may not fit.";

        public const string LowWarning = "Under 16 GB the AI models, speech recognition and the rooms' music may not all fit, and Domovoi gets slow.";

        public const string TrainingNote = "Training wake words needs 24 GB.";

        public const string TaskManager = "Task Manager shows Domovoi's virtual machine as \"VmmemWSL\". It counts file cache too, so it can look bigger than what Domovoi's programs use.";

        public const string Scope = "The limit is for Domovoi's own Linux system only: it is kept in the .wslconfig of Domovoi's hidden account. Your own WSL distros and Docker Desktop keep their own settings. If you run them too, each runs in its own virtual machine (another VmmemWSL), and they all share this PC's memory.";

        public const string Applies = "A new limit applies when Domovoi's Linux system next starts: when Windows restarts, or when you restart Domovoi now (it is offline for a couple of minutes).";

        // What this size means for answers at once.
        public static string AnswersAtOnce(int gb)
        {
            if (gb < TwoAnswersGb) return "At this size the AI models answer one request at a time.";
            if (gb < ThreeAnswersGb) return "At this size the AI models answer up to two requests at once.";
            return "At this size the AI models answer up to three requests at once.";
        }

        // The size's notes, in the order the page shows them.
        public static List<string> Notes(int gb)
        {
            var n = new List<string>();
            n.Add(AnswersAtOnce(gb));
            if (gb < AiModels.StandardMinCapGb)
                n.Add("Under " + Inv.S(AiModels.StandardMinCapGb) + " GB a first Setup installs the smaller AI models, and larger ones may not fit.");
            if (gb < WarnBelowGb) n.Add(LowWarning);
            if (gb < TrainingGb) n.Add(TrainingNote);
            return n;
        }

        public static bool Warns(int gb) { return gb < WarnBelowGb; }

        // "6.2" GB from MiB, one decimal, invariant.
        public static string Gb(int mib)
        {
            return (Math.Round(mib / 1024.0, 1)).ToString("0.0", CultureInfo.InvariantCulture);
        }

        // The tray's menu line. U+00B7 is the middle dot.
        public static string TrayLine(MemoryReport r, DateTime nowUtc)
        {
            if (r == null) return null;
            DateTime? at = r.WrittenUtc;
            bool fresh = at.HasValue && nowUtc - at.Value <= FreshFor && at.Value - nowUtc <= TimeSpan.FromMinutes(5);
            string change = " \u00B7 change...";
            if (fresh && r.InUseMib.HasValue)
                return "Memory: using " + Gb(r.InUseMib.Value) + " of " + Inv.S(r.CapGb) + " GB" + change;
            return "Memory: up to " + Inv.S(r.CapGb) + " GB" + change;
        }

        // The tray's second line when the VM runs on another size than the
        // .wslconfig now says; null when it doesn't.
        public static string RestartLine(MemoryReport r, DateTime nowUtc)
        {
            if (r == null || !r.RestartNeeded) return null;
            DateTime? at = r.WrittenUtc;
            if (!at.HasValue || nowUtc - at.Value > FreshFor) return null;
            return "Restart Domovoi to use " + Inv.S(r.CapGb) + " GB (it runs on about " + Gb(r.RunningMib.Value) + " GB)";
        }

        // -- the VM's own figures ------------------------------------------

        // A VM whose MemTotal reads runningGib runs on a memory=fileGb cap:
        // the kernel keeps a little for itself (a 64 GB cap reads about
        // 62.5), so a few percent under counts as the same
        // (domovoi/host_limits.py memory_matches).
        public static bool Matches(int fileGb, double runningGib)
        {
            return fileGb - Math.Max(1.0, fileGb * 0.06) <= runningGib && runningGib <= fileGb + 0.25;
        }

        // /proc/meminfo's MemTotal and MemFree; null when either is missing.
        public static MemInfo ParseMeminfo(string text)
        {
            if (text == null) return null;
            long total = -1, free = -1;
            foreach (string raw in text.Replace("\r\n", "\n").Split('\n'))
            {
                string[] p = raw.Split(new[] { ' ', '\t' }, StringSplitOptions.RemoveEmptyEntries);
                if (p.Length < 2) continue;
                long kb;
                if (!long.TryParse(p[1], NumberStyles.None, CultureInfo.InvariantCulture, out kb)) continue;
                if (p[0] == "MemTotal:") total = kb;
                else if (p[0] == "MemFree:") free = kb;
            }
            if (total <= 0 || free < 0 || free > total || total / 1024 > int.MaxValue) return null;
            return new MemInfo { TotalMib = (int)(total / 1024), FreeMib = (int)(free / 1024) };
        }

        public static string[] MeminfoArgs(string distro)
        {
            return new[] { "-d", distro, "-u", HardwareLimits.ServiceUser, "--cd", "/", "--exec", "/usr/bin/head", "-c", "8192", "/proc/meminfo" };
        }

        // -- which choice counts --------------------------------------------

        // Take the dashboard's request only when it was written after the
        // last choice made on Windows (Setup's page or the tray), so an old
        // request.json can't undo a newer choice. A request without `at` is
        // older than any Windows choice.
        public static bool NewerThanWindowsChoice(LimitsRequest req, DateTime? windowsChoiceUtc)
        {
            if (req == null || req.Choice == null) return false;
            if (!windowsChoiceUtc.HasValue) return true;
            return req.AtUtc.HasValue && req.AtUtc.Value > windowsChoiceUtc.Value;
        }

        public static DateTime? ParseUtc(string iso)
        {
            DateTime t;
            if (iso == null || !DateTime.TryParse(iso, CultureInfo.InvariantCulture, DateTimeStyles.AdjustToUniversal | DateTimeStyles.AssumeUniversal, out t))
                return null;
            return DateTime.SpecifyKind(t, DateTimeKind.Utc);
        }

        // The household's limits with a new memory size and the processor
        // count kept.
        public static LimitsChoice WithMemory(LimitsChoice stored, int gb)
        {
            var c = new LimitsChoice();
            c.MemoryGb = gb;
            c.Processors = stored != null ? stored.Processors : null;
            return c;
        }

        // The request a "memory" verb carries, checked: the size inside this
        // PC's bounds (not clamped: a number outside is refused), restart a
        // bool. null and why when it isn't.
        public static int? CheckRequest(Dictionary<string, object> d, LimitsBounds b, out bool restart, out string why)
        {
            restart = false;
            why = null;
            if (d == null) { why = "no request"; return null; }
            int? gb = Json.Int(d, "memory_gb");
            if (gb == null) { why = "memory_gb is not a whole number"; return null; }
            if (gb.Value < b.MemoryMin || gb.Value > b.MemoryMax)
            {
                why = "memory_gb must be " + Inv.S(b.MemoryMin) + " to " + Inv.S(b.MemoryMax) + " on this PC";
                return null;
            }
            bool? r = Json.Bool(d, "restart");
            if (!Json.IsNull(d, "restart") && r == null) { why = "restart is not true or false"; return null; }
            restart = r == true;
            return gb;
        }

        // The helper's exit codes for "memory" (the tray reads them).
        public const int ExitSaved = 0;
        public const int ExitRestartWaits = 4;
        public const int ExitNotRunning = 5;
    }
}
