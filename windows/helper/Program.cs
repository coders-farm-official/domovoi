// DomovoiSetupHelper.exe: the work Domovoi Setup and its uninstaller do on
// Windows, one verb per call, so Setup's Pascal script stays a UI. It is
// installed in C:\Program Files\Domovoi (admin-owned) and every verb that
// changes the PC runs from there, elevated, as Setup's child. Only the
// read-only preflight, check-media, existing-house and saved-ai (which
// changes nothing but a one-off request file in host\in, deleted again) also run from Setup's
// temporary folder, before anything is installed, the way Setup's own
// engine does.
//
// Output: key=value lines on stdout (Setup reads them); "error=" and exit
// code 1 on failure. install.log gets a line per change. The account's
// password and the setup code never reach either (the setup-code verb
// prints the code to stdout only, for Setup's finish page).
//
//   preflight [--ports-only] [--skip-internet] [--installing] [--have-image]   read-only
//   vmp-status | wsl-status | host-status | plan    read-only
//   host-stop
//   saved-ai                 what Setup's AI page starts at (a re-run: the
//                            household's answer, through DomovoiHost)
//   prepare --internet A [--ai yes|no|keep] --media-root DIR --commit SHA
//   account --exe PATH [--no-deny-logon]
//   media
//   firewall [--subnet CIDR]
//   job --image P --image-sha256 H --provision P --provision-sha256 H --repo-url U --ref SHA [--track-branch stable|main] [--lan-ip IP|auto|none] [--kit DIR]
//       [--restore-identity FILE] [--import-in-place]   S3-4: a house identity backup; the kept disk
//       [--memory-gb N]                                 1.6.0: Setup's memory page, when the slider moved
//   kit-check --kit DIR --commit SHA --version V --ubuntu-name N --ubuntu-sha256 H
//             --wsl-msi-name N --wsl-msi-sha256 H [--need-wsl] [--provision-sha256 H]   read-only (KitCheck.cs)
//   Any verb with --offline: an install from an offline kit; nothing may
//   reach beyond this PC (NetGuard throws).
//   check-media --root DIR                          read-only
//   host-start | host-retry | host-park | setup-code | record-ai
//   run-update --from DIR --run NAME --tag T [--commit SHA] [--linuxfirst]   the Windows step, elevated (Update.cs)
//   linux-update [--wait] [--run NAME]              the Linux part of the Windows update (Update.cs)
//   saved-answers                                   read-only: the answers Setup's update mode keeps
//   existing-house                                  read-only: house=yes when a Domovoi with data is here (Steps.ExistingHouse)
//   adopt-kept --dir DIR                            S3-4: move a kept distro disk back in
//   kept-data | check-backup --file FILE            S3-4, read-only: kept data; a backup's shape
//   uninstall [--dry-run] [--keep-data] [--setup-undo]   exit 3: done, with leftovers (--setup-undo: Setup's own undo, UninstallDisk)
//   memory --gb N [--restart]                       the tray's "Memory ... change": DomovoiHost keeps the
//                                                   new limit and, with --restart, restarts Domovoi's Linux
//                                                   system (exit 4: the restart waits for an update; 5:
//                                                   kept, Domovoi isn't running to restart) (MemoryStep.cs)
//   reset-admin             the tray's "Reset the admin password...": a one-time code for the
//                            dashboard on this PC, in a window of its own (AdminResetStep.cs)
//   copy-logs --kind install|uninstall --dest DIR [--uninstall-log FILE] [--note ID]   (ID: the tray's note, common\LogsFolder.cs)

using System;
using System.Collections.Generic;
using System.IO;
using System.Security.Principal;
using System.Text;

namespace Domovoi.Windows.Helper
{
    sealed class Output
    {
        readonly Log log;

        public Output(Log log) { this.log = log; }

        public void Kv(string key, string value)
        {
            string v = (value ?? "").Replace("\r", " ").Replace("\n", " ");
            Console.Out.WriteLine(key + "=" + v);
            Console.Out.Flush();
        }

        // A change made, or a step taken: stdout and the log.
        public void Say(string message)
        {
            Kv("info", message);
            if (log != null) log.Write(message);
        }

        public void LogOnly(string message)
        {
            if (log != null) log.Write(message);
        }
    }

    static class Program
    {
        static readonly HashSet<string> ReadOnly = new HashSet<string> { "preflight", "vmp-status", "wsl-status", "host-status", "plan", "check-media", "saved-answers", "kit-check", "kept-data", "check-backup", "existing-house", "help" };

        static int Main(string[] argv)
        {
            Console.OutputEncoding = new UTF8Encoding(false);
            if (argv.Length == 0 || argv[0] == "help" || argv[0] == "--help")
            {
                Console.Out.WriteLine("DomovoiSetupHelper: run by Domovoi Setup and its uninstaller; see docs/WINDOWS_HOST.md.");
                return argv.Length == 0 ? 2 : 0;
            }
            string verb = argv[0];
            Args a;
            try { a = new Args(argv); }
            catch (ArgumentException e) { Console.Out.WriteLine("error=" + e.Message); return 2; }

            bool dry = a.Flag("--dry-run");
            NetGuard.Offline = a.Flag("--offline");
            bool elevated = new WindowsPrincipal(WindowsIdentity.GetCurrent()).IsInRole(WindowsBuiltInRole.Administrator);
            if (!ReadOnly.Contains(verb) && !(verb == "uninstall" && dry) && !elevated)
            {
                Console.Out.WriteLine("error=this needs an elevated (administrator) prompt");
                return 2;
            }
            Log log = null;
            if (verb == "uninstall" && !dry)
            {
                // install.log goes with C:\ProgramData\Domovoi; the uninstall's
                // own record stays in the caller's temp folder.
                string tmp = Path.Combine(Path.GetTempPath(), "domovoi-uninstall-" + DateTime.Now.ToString("yyyyMMdd-HHmmss") + ".log");
                log = new Log(tmp, 10L * 1024 * 1024);
                Console.Out.WriteLine("log=" + tmp);
            }
            else if (!ReadOnly.Contains(verb) && Directory.Exists(Paths.State))
            {
                // state\ is Administrators and SYSTEM only: domovoi-svc can't
                // touch the elevated helper's log.
                log = new Log(Paths.InstallLog, 10L * 1024 * 1024);
            }
            var o = new Output(log);
            try
            {
                if (log != null) log.Write("helper " + verb + " (" + WindowsIdentity.GetCurrent().Name + ")");
                switch (verb)
                {
                    case "preflight": Preflight.Run(o, a.Flag("--ports-only"), a.Flag("--skip-internet"), a.Flag("--installing"), a.Flag("--have-image")); return 0;
                    case "vmp-status": o.Kv("vmp", Preflight.VmpState()); return 0;
                    case "wsl-status":
                        {
                            string v = Preflight.WslVersion();
                            o.Kv("wsl_version", v ?? "");
                            o.Kv("wsl", Preflight.WslStatus(v));
                            return 0;
                        }
                    case "host-stop": HostService.Stop(180, o.Say); return 0;
                    case "prepare": Steps.Prepare(o, a.Req("--internet"), a.Opt("--ai") ?? "yes", a.Req("--media-root"), a.Req("--commit")); return 0;
                    case "account": Steps.AccountAndService(o, a.Req("--exe"), !a.Flag("--no-deny-logon")); return 0;
                    case "media": Steps.Media(o); return 0;
                    case "firewall": Steps.FirewallRules(o, a.Opt("--subnet")); return 0;
                    case "job":
                        Steps.WriteJob(o, a.Req("--image"), a.Req("--image-sha256"), a.Req("--provision"), a.Req("--provision-sha256"),
                            a.Req("--repo-url"), a.Req("--ref"), a.Opt("--track-branch") ?? "stable", a.Opt("--lan-ip") ?? "auto", a.Opt("--kit"),
                            a.Opt("--restore-identity"), a.Flag("--import-in-place"), a.Opt("--memory-gb"), a.Flag("--keep-ollama"));
                        return 0;
                    case "kit-check": KitCheck.Run(o, a); return 0;
                    case "host-start": Steps.HostStart(o); return 0;
                    case "host-status": Steps.HostStatusOut(o); return 0;
                    case "host-retry": Steps.HostRetry(o); return 0;
                    case "host-park": Steps.HostPark(o); return 0;
                    case "existing-house": Steps.ExistingHouse(o); return 0;
                    case "check-media": Steps.CheckMedia(o, a.Req("--root")); return 0;
                    case "setup-code": return Steps.ReadSetupCode(o, a.Opt("--lan-ip"));
                    case "saved-ai": Steps.SavedAi(o); return 0;
                    case "record-ai": Steps.RecordAi(o); return 0;
                    case "plan": Steps.Plan(o); return 0;
                    case "linux-update": return Update.LinuxUpdate(o, a.Flag("--wait"), a.Opt("--run"));
                    case "run-update": return Update.RunUpdate(o, a.Req("--from"), a.Req("--run"), a.Req("--tag"), a.Opt("--commit"), a.Flag("--linuxfirst"));
                    case "saved-answers": Update.SavedAnswers(o); return 0;
                    case "uninstall": return Uninstall.Run(o, dry, a.Flag("--keep-data"), a.Flag("--setup-undo"));
                    case "adopt-kept": KeptData.Adopt(o, a.Req("--dir")); return 0;
                    case "kept-data": KeptData.Find(o); return 0;
                    case "check-backup": o.Kv("fingerprint", BackupShape.Fingerprint(KeptData.ReadBackup(a.Req("--file")))); return 0;
                    case "memory": return MemoryStep.Run(o, a.Req("--gb"), a.Flag("--restart"));
                    case "reset-admin": return AdminResetStep.Run(o);
                    case "copy-logs": Logs.Copy(o, a.Req("--dest"), a.Req("--kind"), a.Opt("--uninstall-log"), a.Opt("--note")); return 0;
                    default:
                        o.Kv("error", "unknown verb: " + verb);
                        return 2;
                }
            }
            catch (Exception e)
            {
                o.Kv("error", e.Message);
                if (log != null) log.Write("ERROR " + verb + ": " + e);
                return 1;
            }
        }
    }

    sealed class Args
    {
        // The switches that take no value; every other --name takes the next
        // argument as its value. A switch missing here makes the helper stop
        // with "needs a value" (2026-12-08 VM test: --setup-undo, so Setup's
        // own undo stopped at once); tests/Tests.cs parses the uninstaller's
        // own lines, and test_windows_installer.py checks every switch
        // DomovoiSetup.iss passes against this list.
        public static readonly string[] ValueLess =
        {
            "--dry-run", "--ports-only", "--skip-internet", "--have-image", "--no-deny-logon", "--installing", "--wait",
            "--linuxfirst", "--offline", "--need-wsl", "--keep-data", "--import-in-place", "--setup-undo", "--restart",
            "--keep-ollama",
        };

        readonly Dictionary<string, string> values = new Dictionary<string, string>();
        readonly HashSet<string> flags = new HashSet<string>();

        public Args(string[] argv)
        {
            for (int i = 1; i < argv.Length; i++)
            {
                string k = argv[i];
                if (!k.StartsWith("--", StringComparison.Ordinal)) throw new ArgumentException("unexpected argument: " + k);
                if (Array.IndexOf(ValueLess, k) >= 0) { flags.Add(k); continue; }
                if (i + 1 >= argv.Length) throw new ArgumentException(k + " needs a value");
                values[k] = argv[++i];
            }
        }

        public bool Flag(string k) { return flags.Contains(k); }

        public string Opt(string k)
        {
            string v;
            return values.TryGetValue(k, out v) ? v : null;
        }

        public string Req(string k)
        {
            string v = Opt(k);
            if (string.IsNullOrEmpty(v)) throw new ArgumentException(k + " is required");
            return v;
        }
    }
}
