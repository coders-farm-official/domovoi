// Setup's memory page and the tray's "Memory: using A of B GB - change"
// (common\MemoryShare.cs): the slider's range on PCs of every size, the
// words and their thresholds, memory.json, the request DomovoiHost takes,
// which choice wins, and .wslconfig written with the new size and every
// other key kept.

using System;
using System.Collections.Generic;
using System.Linq;
using Domovoi.Windows;
using Domovoi.Windows.Tray;

static partial class Tests
{
    static void MemoryTests()
    {
        const long G = 1024L * 1024 * 1024;

        Run("memory: the slider is 8 GB to the PC's memory minus 4 GB", delegate
        {
            // Installed RAM, what Windows can use unknown: the label minus 4.
            int[] pcs = { 8, 12, 16, 32, 64, 128 };
            int[] max = { 8, 8, 12, 28, 60, 124 };
            for (int i = 0; i < pcs.Length; i++)
            {
                LimitsBounds b = MemoryShare.Bounds(pcs[i] * G, 0);
                Eq(pcs[i], b.RamGb, pcs[i] + " GB: the label");
                Eq(8, b.MemoryMin, pcs[i] + " GB: never under 8");
                Eq(max[i], b.MemoryMax, pcs[i] + " GB: the top");
            }
            // A "16 GB" PC whose firmware takes some (installed 15.7 GiB as
            // the label 16, Windows can use 15.6): the top counts from what
            // Windows can use, whole GB down, as DomovoiHost clamps it.
            LimitsBounds real16 = MemoryShare.Bounds(16 * G, 16 * G - 400L * 1024 * 1024);
            Eq(16, real16.RamGb, "the label stays 16");
            Eq(11, real16.MemoryMax, "15.6 usable: up to 11");
            LimitsBounds real32 = MemoryShare.Bounds(32 * G, 32 * G - G / 3);
            Eq(27, real32.MemoryMax, "31.7 usable: up to 27");
        });

        Run("memory: the page starts at the automatic share, inside the range", delegate
        {
            int[] pcs = { 8, 12, 16, 32, 64, 128 };
            int[] start = { 8, 8, 10, 24, 32, 32 };
            for (int i = 0; i < pcs.Length; i++)
            {
                LimitsBounds b = MemoryShare.Bounds(pcs[i] * G, 0);
                Eq(start[i], MemoryShare.Clamp(WslConfig.MemoryCapGb(pcs[i] * G), b), pcs[i] + " GB: where the slider starts");
            }
            // The default itself is unchanged (8 and 12 GB PCs are refused
            // by the preflight, which needs 16).
            Eq(10, WslConfig.MemoryCapGb(16 * G), "16 GB: still 10");
            Eq(16, Domovoi.Windows.Helper.Preflight.MinRamGb, "Setup needs 16 GB");
        });

        Run("memory: the words", delegate
        {
            Eq("Domovoi may use up to 10 GB of your 16 GB of memory.", MemoryShare.Headline(10, 16), "headline");
            Eq("6.2", MemoryShare.Gb(6349), "one decimal");
            Eq("10.0", MemoryShare.Gb(10240), "whole");
            Eq("0.0", MemoryShare.Gb(0), "nothing");
            True(MemoryShare.TaskManager.Contains("\"VmmemWSL\""), "Task Manager's name");
            True(MemoryShare.Scope.Contains(".wslconfig") && MemoryShare.Scope.Contains("Docker Desktop") && MemoryShare.Scope.Contains("share this PC's memory"),
                 "what the limit covers, and what it doesn't");
            True(MemoryShare.Cost.Contains("more slowly") && MemoryShare.Cost.Contains("fewer requests at once") && MemoryShare.Cost.Contains("larger AI models may not fit"),
                 "what a lower value costs");
            // The dashboard's own warning, word for word (web/static/health.jsx).
            Eq("Under 16 GB the AI models, speech recognition and the rooms' music may not all fit, and Domovoi gets slow.", MemoryShare.LowWarning, "warning");
        });

        Run("memory: the warnings follow the size", delegate
        {
            True(MemoryShare.Warns(15) && MemoryShare.Warns(8), "under 16 warns");
            True(!MemoryShare.Warns(16) && !MemoryShare.Warns(32), "16 and up don't");
            List<string> n8 = MemoryShare.Notes(8), n15 = MemoryShare.Notes(15), n16 = MemoryShare.Notes(16),
                n22 = MemoryShare.Notes(22), n23 = MemoryShare.Notes(23), n24 = MemoryShare.Notes(24), n48 = MemoryShare.Notes(48);
            True(n8.Contains(MemoryShare.LowWarning) && n15.Contains(MemoryShare.LowWarning), "low warning under 16");
            True(!n16.Contains(MemoryShare.LowWarning), "none at 16");
            True(n23.Contains(MemoryShare.TrainingNote) && !n24.Contains(MemoryShare.TrainingNote), "training needs 24");
            True(n22.Any(s => s.Contains("smaller AI models")) && !n23.Any(s => s.Contains("smaller AI models")), "the standard models from 23");
            Eq("At this size the AI models answer one request at a time.", n23[0], "one at a time under 24");
            Eq("At this size the AI models answer up to two requests at once.", n24[0], "two from 24");
            Eq("At this size the AI models answer up to two requests at once.", MemoryShare.Notes(47)[0], "two up to 47");
            Eq("At this size the AI models answer up to three requests at once.", n48[0], "three from 48");
            Eq(1, n48.Count, "a big share has nothing else to say");
        });

        DateTime now = new DateTime(2026, 12, 2, 12, 0, 0, DateTimeKind.Utc);
        Func<MemoryReport> report = delegate
        {
            return new MemoryReport { RamGb = 32, MinGb = 8, MaxGb = 27, DefaultGb = 24, CapGb = 24, RunningMib = 23800, InUseMib = 6349, WrittenAt = "2026-12-02T11:59:40Z" };
        };

        Run("memory: the tray's line", delegate
        {
            MemoryReport r = report();
            Eq("Memory: using 6.2 of 24 GB \u00B7 change...", MemoryShare.TrayLine(r, now), "using A of B");
            Eq("Memory: up to 24 GB \u00B7 change...", MemoryShare.TrayLine(r, now.AddMinutes(10)), "an old report shows only the limit");
            r.InUseMib = null;
            Eq("Memory: up to 24 GB \u00B7 change...", MemoryShare.TrayLine(r, now), "Domovoi not up: only the limit");
            True(MemoryShare.TrayLine(null, now) == null, "no report: no line");
            Eq(null, MemoryShare.RestartLine(report(), now), "runs on its limit: nothing to restart");
            MemoryReport moved = report(); moved.CapGb = 16;
            True(moved.RestartNeeded, "the VM runs on 23.2, the file says 16");
            Eq("Restart Domovoi to use 16 GB (it runs on about 23.2 GB)", MemoryShare.RestartLine(moved, now), "restart line");
            Eq(null, MemoryShare.RestartLine(moved, now.AddMinutes(10)), "not from an old report");
        });

        Run("memory: memory.json round trip, and only its own shape", delegate
        {
            MemoryReport r = report();
            string t = Json.Serialize(r.ToJson());
            MemoryReport back = MemoryReport.FromJson(Json.ParseObject(t));
            Eq(32, back.RamGb, "ram"); Eq(8, back.MinGb, "min"); Eq(27, back.MaxGb, "max");
            Eq(24, back.DefaultGb, "default"); Eq(24, back.CapGb, "cap");
            Eq(23800, back.RunningMib.Value, "running"); Eq(6349, back.InUseMib.Value, "in use");
            Eq("2026-12-02T11:59:40Z", back.WrittenAt, "time");
            Eq(now.AddSeconds(-20), back.WrittenUtc.Value, "time parsed");
            var down = report(); down.RunningMib = null; down.InUseMib = null;
            True(!MemoryReport.FromJson(Json.ParseObject(Json.Serialize(down.ToJson()))).RunningMib.HasValue, "null while down");
            foreach (string bad in new[] { "{\"v\":2}", "{\"v\":1,\"ram_gb\":32}",
                     "{\"v\":1,\"ram_gb\":32,\"min_gb\":8,\"max_gb\":4,\"default_gb\":24,\"cap_gb\":24}",
                     "{\"v\":1,\"ram_gb\":32,\"min_gb\":8,\"max_gb\":27,\"default_gb\":24,\"cap_gb\":\"24\"}",
                     "{\"v\":1,\"ram_gb\":32,\"min_gb\":8,\"max_gb\":27,\"default_gb\":24,\"cap_gb\":24,\"in_use_mib\":-1}" })
                Throws<FormatException>(delegate { MemoryReport.FromJson(Json.ParseObject(bad)); }, bad);
            string path = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "domovoi-memtest-" + Guid.NewGuid().ToString("N") + ".json");
            try
            {
                System.IO.File.WriteAllText(path, t);
                Eq(24, TrayApp.ReadMemory(path).CapGb, "the tray reads it");
                System.IO.File.WriteAllText(path, "not json");
                True(TrayApp.ReadMemory(path) == null, "nonsense reads as none");
                System.IO.File.WriteAllText(path, new string(' ', MemoryShare.MaxReportBytes + 1));
                True(TrayApp.ReadMemory(path) == null, "too big reads as none");
            }
            finally { System.IO.File.Delete(path); }
            True(TrayApp.ReadMemory(path) == null, "no file: none");
        });

        Run("memory: /proc/meminfo", delegate
        {
            MemInfo m = MemoryShare.ParseMeminfo("MemTotal:       24371608 kB\nMemFree:         17870000 kB\nMemAvailable:   20000000 kB\n");
            Eq(23800, m.TotalMib, "total"); Eq(17451, m.FreeMib, "free"); Eq(6349, m.InUseMib, "in use");
            True(MemoryShare.ParseMeminfo("MemTotal: 100 kB\n") == null, "no MemFree");
            True(MemoryShare.ParseMeminfo("MemTotal: 100 kB\nMemFree: 200 kB\n") == null, "free over total");
            True(MemoryShare.ParseMeminfo("MemTotal: x kB\nMemFree: 1 kB\n") == null, "not a number");
            True(MemoryShare.ParseMeminfo(null) == null, "nothing");
            SeqEq(new[] { "-d", "domovoi", "-u", "domovoi", "--cd", "/", "--exec", "/usr/bin/head", "-c", "8192", "/proc/meminfo" },
                  MemoryShare.MeminfoArgs("domovoi"), "read as the service user, bounded");
            True(MemoryShare.Matches(24, 23.2) && MemoryShare.Matches(64, 62.5) && !MemoryShare.Matches(16, 23.2) && !MemoryShare.Matches(24, 16),
                 "a cap and what the VM reads");
        });

        Run("memory: the request DomovoiHost takes", delegate
        {
            LimitsBounds b = MemoryShare.Bounds(32 * G, 0);
            bool restart; string why;
            Eq(12, MemoryShare.CheckRequest(Json.ParseObject("{\"v\":1,\"verb\":\"memory\",\"memory_gb\":12,\"restart\":true}"), b, out restart, out why).Value, "in range");
            True(restart, "restart asked");
            Eq(28, MemoryShare.CheckRequest(Json.ParseObject("{\"memory_gb\":28}"), b, out restart, out why).Value, "the top");
            True(!restart, "no restart unless asked");
            True(MemoryShare.CheckRequest(Json.ParseObject("{\"memory_gb\":29}"), b, out restart, out why) == null && why == "memory_gb must be 8 to 28 on this PC", "over the top is refused, not clamped");
            True(MemoryShare.CheckRequest(Json.ParseObject("{\"memory_gb\":7}"), b, out restart, out why) == null, "under 8");
            True(MemoryShare.CheckRequest(Json.ParseObject("{\"memory_gb\":12.5}"), b, out restart, out why) == null, "a fraction");
            True(MemoryShare.CheckRequest(Json.ParseObject("{\"memory_gb\":\"12\"}"), b, out restart, out why) == null, "a string");
            True(MemoryShare.CheckRequest(Json.ParseObject("{\"memory_gb\":12,\"restart\":\"yes\"}"), b, out restart, out why) == null, "restart must be a bool");
            Eq("memory --gb 12 --restart", Admin.MemoryArguments(12, true), "the helper's arguments");
            Eq("memory --gb 12", Admin.MemoryArguments(12, false), "without a restart");
            Throws<ArgumentException>(delegate { Admin.MemoryArguments(0, false); }, "not a size");
        });

        Run("memory: the newest choice wins", delegate
        {
            var req = new LimitsRequest { State = "ok", Choice = new LimitsChoice { MemoryGb = 20 }, At = "2026-12-02T10:00:00Z",
                                          AtUtc = new DateTime(2026, 12, 2, 10, 0, 0, DateTimeKind.Utc) };
            True(MemoryShare.NewerThanWindowsChoice(req, null), "no Windows choice: the dashboard's counts");
            True(!MemoryShare.NewerThanWindowsChoice(req, new DateTime(2026, 12, 2, 11, 0, 0, DateTimeKind.Utc)), "an older request can't undo the tray's choice");
            True(MemoryShare.NewerThanWindowsChoice(req, new DateTime(2026, 12, 2, 9, 0, 0, DateTimeKind.Utc)), "a newer dashboard save wins");
            req.AtUtc = null;
            True(!MemoryShare.NewerThanWindowsChoice(req, new DateTime(2026, 12, 2, 9, 0, 0, DateTimeKind.Utc)), "a request without a time is older");
            True(!MemoryShare.NewerThanWindowsChoice(new LimitsRequest(), null), "no request: nothing to take");
            Eq(new DateTime(2026, 12, 2, 11, 0, 0, DateTimeKind.Utc), MemoryShare.ParseUtc(new DateTime(2026, 12, 2, 11, 0, 0, DateTimeKind.Utc).ToString("o")).Value, "round trip of the stored time");
            True(MemoryShare.ParseUtc("nope") == null && MemoryShare.ParseUtc(null) == null, "nonsense");
            LimitsChoice kept = MemoryShare.WithMemory(new LimitsChoice { MemoryGb = 20, Processors = 6 }, 12);
            Eq(12, kept.MemoryGb.Value, "new size"); Eq(6, kept.Processors.Value, "the cores kept");
            True(!MemoryShare.WithMemory(null, 12).Processors.HasValue, "automatic cores stay automatic");
        });

        Run("memory: .wslconfig gets the new size and keeps everything else", delegate
        {
            var o = new WslConfigOptions { MemoryGb = 24, SwapFile = @"C:\ProgramData\Domovoi\wsl\swap.vhdx" };
            string job = WslConfig.Render(o);
            string t = HardwareLimits.Apply(job, MemoryShare.WithMemory(new LimitsChoice(), 12));
            Eq(12, HardwareLimits.InFile(t).MemoryGb.Value, "round trip: 12");
            True(!HardwareLimits.InFile(t).Processors.HasValue, "no processors= added");
            string[] a = job.Split('\n'), c = t.Split('\n');
            Eq(a.Length, c.Length, "same number of lines");
            for (int i = 0; i < a.Length; i++)
                if (!a[i].StartsWith("memory=")) Eq(a[i], c[i], "line " + i + " kept");
            Eq(t, HardwareLimits.Apply(t, MemoryShare.WithMemory(new LimitsChoice(), 12)), "applying it again changes nothing");
            Eq(24, HardwareLimits.InFile(HardwareLimits.Apply(t, MemoryShare.WithMemory(new LimitsChoice(), 24))).MemoryGb.Value, "and back");
            // A file with keys and sections Domovoi didn't write, CRLF.
            string other = "# mine\r\n[wsl2]\r\nkernelCommandLine = quiet\r\nmemory=10GB\r\nprocessors=4\r\nswap=0\r\n\r\n[user]\r\nmemory=99GB\r\n";
            string t2 = HardwareLimits.Apply(other, MemoryShare.WithMemory(new LimitsChoice { Processors = 4 }, 16));
            Eq("# mine\n[wsl2]\nkernelCommandLine = quiet\nmemory=16GB\nprocessors=4\nswap=0\n\n[user]\nmemory=99GB\n", t2, "only [wsl2] memory= changes; the cores kept");
            LimitsChoice back = HardwareLimits.InFile(t2);
            Eq(16, back.MemoryGb.Value, "read back"); Eq(4, back.Processors.Value, "cores read back");
        });

        Run("memory: Setup's pick travels in job.json", delegate
        {
            var j = new HostJob();
            j.Image = @"C:\ProgramData\Domovoi\host\in\ubuntu.wsl"; j.ImageSha256 = new string('a', 64);
            j.Provision = @"C:\ProgramData\Domovoi\host\in\provision.sh"; j.ProvisionSha256 = new string('b', 64);
            j.WslConfig = "[wsl2]\nmemory=10GB\n";
            HostJob none = HostJob.FromJson(Json.ParseObject(Json.Serialize(j.ToJson())));
            True(!none.MemoryChoiceGb.HasValue && none.MemoryChoiceId == null, "no pick");
            True(!j.ToJson().ContainsKey("memory_choice_gb"), "and nothing written");
            j.MemoryChoiceGb = 12; j.MemoryChoiceId = new string('c', 32);
            HostJob back = HostJob.FromJson(Json.ParseObject(Json.Serialize(j.ToJson())));
            Eq(12, back.MemoryChoiceGb.Value, "the pick"); Eq(new string('c', 32), back.MemoryChoiceId, "its id");
            var noId = j.ToJson(); noId.Remove("memory_choice_id");
            Throws<FormatException>(delegate { HostJob.FromJson(Json.ParseObject(Json.Serialize(noId))); }, "a pick needs its id");
            var small = j.ToJson(); small["memory_choice_gb"] = 4;
            Throws<FormatException>(delegate { HostJob.FromJson(Json.ParseObject(Json.Serialize(small))); }, "never under 8");
            var badId = j.ToJson(); badId["memory_choice_id"] = "../x";
            Throws<FormatException>(delegate { HostJob.FromJson(Json.ParseObject(Json.Serialize(badId))); }, "an id is 32 hex digits");
        });

        Run("memory: the limits report says where the choice was made", delegate
        {
            LimitsBounds b = HardwareLimits.Bounds(32 * G, 8);
            var chosen = new LimitsChoice { MemoryGb = 12 };
            DateTime t = new DateTime(2026, 12, 2, 5, 0, 0, DateTimeKind.Utc);
            Eq("windows", Json.Str(Json.ParseObject(HardwareLimits.Report(b, chosen, chosen, chosen, null, "none", t, "windows")), "chosen_from"), "windows");
            Eq("dashboard", Json.Str(Json.ParseObject(HardwareLimits.Report(b, chosen, chosen, chosen, null, "none", t, "dashboard")), "chosen_from"), "dashboard");
            True(Json.IsNull(Json.ParseObject(HardwareLimits.Report(b, chosen, chosen, chosen, null, "none", t, "elsewhere")), "chosen_from"), "anything else: null");
            True(Json.IsNull(Json.ParseObject(HardwareLimits.Report(b, chosen, chosen, chosen, null, "none", t)), "chosen_from"), "unknown: null");
        });

        Run("memory: what the tray says after the helper ran", delegate
        {
            True(TrayApp.MemoryOutcome("cancelled", -1, 12, true) == null, "said no to Windows: nothing");
            string[] w = TrayApp.MemoryOutcome(null, MemoryShare.ExitSaved, 12, true);
            Eq("info", w[2], "restarting"); True(w[1].StartsWith("Domovoi may now use up to 12 GB."), w[1]);
            w = TrayApp.MemoryOutcome(null, MemoryShare.ExitSaved, 12, false);
            True(w[1].Contains("next starts"), "applies at the next start");
            w = TrayApp.MemoryOutcome(null, MemoryShare.ExitRestartWaits, 12, true);
            Eq("warn", w[2], "the restart waits"); True(w[1].Contains("update"), w[1]);
            w = TrayApp.MemoryOutcome(null, MemoryShare.ExitNotRunning, 12, true);
            True(w[1].Contains("isn't running"), w[1]);
            w = TrayApp.MemoryOutcome(null, 1, 12, false);
            Eq("warn", w[2], "failed"); True(w[1].StartsWith("The limit wasn't changed"), w[1]);
            w = TrayApp.MemoryOutcome("it is still running", -1, 12, false);
            True(w[1].Contains("it is still running"), w[1]);
        });
    }
}
