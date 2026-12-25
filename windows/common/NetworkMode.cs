// The WSL networking mode actually in effect. Domovoi needs "mirrored": in
// any other, rooms and phones can't reach it, and Windows reaches it
// through a relay of its own, which HouseDoor.cs refuses like any other
// Windows program. .wslconfig says what was asked for; WSL can fall back.
//
// DomovoiHost asks inside the distro (wslinfo --networking-mode, which
// prints the running mode: WSL's src/linux/init/wslinfo.cpp) and writes the
// answer to host\out\network.json; the tray words what it says. The report
// changes words only, never what is sent.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;

namespace Domovoi.Windows
{
    public static class NetworkMode
    {
        public const string Needed = "mirrored";
        public const string TrayFile = "network.json";

        public const string Problem = "Domovoi's Linux side isn't using the network mode it needs";
        public const string WhatToDo = "Update Windows and WSL, then restart this PC.";

        // Whether this PC's Domovoi has been up before, from DomovoiHost's
        // state: the current job's result alone isn't enough (an update is
        // a new job, and a failed one overwrites it).
        public static bool RanBefore(Dictionary<string, object> state)
        {
            return Json.Bool(state, "provisioned_once") == true || Json.Str(state, "result") == "ok" || Json.Bool(state, "head_verified") == true;
        }

        // Setup is stopped only for a first install in a wrong mode: never an
        // update or a repair of a house that is there, and never on a state
        // that can't be read (null).
        public static bool StopsSetup(string mode, Dictionary<string, object> state)
        {
            return Wrong(mode) && state != null && !RanBefore(state);
        }

        // What Setup's failure page says for a first install.
        public static string Refusal(string mode)
        {
            return Problem + ": WSL is running it in \"" + mode + "\" mode, not mirrored, so rooms and phones couldn't reach it. "
                + "Update Windows, run \"wsl --update\" in a terminal, restart this PC, then run Setup again.";
        }

        // wslinfo.cpp's words ("virtioproxy": an older WSL's). Anything
        // else is no answer.
        static readonly string[] Known = { Needed, "nat", "bridged", "consomme", "virtioproxy", "none" };

        public static string Parse(string output)
        {
            string s = (output ?? "").Trim().ToLowerInvariant();
            return Array.IndexOf(Known, s) >= 0 ? s : null;
        }

        public static bool Wrong(string mode) { return mode != null && mode != Needed; }

        public static string[] Args(string distro)
        {
            return new[] { "-d", distro, "-u", "root", "--cd", "/", "--exec", "/usr/bin/wslinfo", "--networking-mode" };
        }

        public static string Render(string mode, DateTime utc)
        {
            return Json.Serialize(new Dictionary<string, object>
            {
                { "schema", 1 }, { "networking_mode", mode }, { "written_at", utc.ToString("yyyy-MM-ddTHH:mm:ssZ", CultureInfo.InvariantCulture) },
            }) + "\n";
        }

        // How long a report stands: DomovoiHost writes one a minute.
        public static readonly TimeSpan Fresh = TimeSpan.FromMinutes(10);

        // The mode in a report, or null: no file, not one, or an old one.
        public static string Read(string path, DateTime utc)
        {
            try
            {
                var f = new FileInfo(path);
                if (!f.Exists || f.Length > 4096) return null;
                Dictionary<string, object> d = Json.ParseObject(File.ReadAllText(f.FullName, Encoding.UTF8));
                DateTime at;
                if (!DateTime.TryParse(Json.Str(d, "written_at"), CultureInfo.InvariantCulture, DateTimeStyles.AdjustToUniversal | DateTimeStyles.AssumeUniversal, out at)
                    || utc - at > Fresh || at - utc > Fresh) return null;
                return Parse(Json.Str(d, "networking_mode"));
            }
            catch (IOException) { return null; }
            catch (UnauthorizedAccessException) { return null; }
            catch (FormatException) { return null; }
            catch (ArgumentException) { return null; }
            catch (InvalidOperationException) { return null; }
        }

        // DomovoiHost's report on this PC (the tests point it elsewhere).
        public static string ReportPath;

        public static bool WrongNow()
        {
            return Wrong(Read(ReportPath ?? Path.Combine(Paths.HostOut, TrayFile), DateTime.UtcNow));
        }
    }
}
