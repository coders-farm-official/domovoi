// helper memory --gb N [--restart]: the tray's "Memory: ... change", run
// elevated after Windows' permission prompt (the tray runs as the
// household's user, who can't write the hidden account's .wslconfig or
// DomovoiHost's state). One request to DomovoiHost (verb "memory",
// common\MemoryShare.cs); DomovoiHost keeps the limit as the household's
// choice, writes .wslconfig and, with --restart, restarts Domovoi's Linux
// system its own way (never `wsl --shutdown` from here: as this
// administrator that would stop every WSL distro of theirs).
//
// Exit 0: kept (and the restart started, if asked); 4: kept, the restart
// waits because an update or restart of Domovoi runs; 5: kept, Domovoi
// isn't running, so nothing to restart (it starts with the new size);
// 1: not kept (error= says why).

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.ServiceProcess;
using System.Threading;

namespace Domovoi.Windows.Helper
{
    static class MemoryStep
    {
        public static int Run(Output o, string gbText, bool restart)
        {
            int gb;
            if (!int.TryParse(gbText, NumberStyles.None, CultureInfo.InvariantCulture, out gb) || gb < 1 || gb > 4096)
                throw new ArgumentException("--gb takes a whole number of GB");
            using (var s = HostService.Find())
            {
                if (s == null) throw new InvalidOperationException("Domovoi isn't installed on this PC (no " + Paths.ServiceName + ")");
                s.Refresh();
                if (s.Status != ServiceControllerStatus.Running) throw new InvalidOperationException(Paths.ServiceName + " isn't running, so the limit can't be changed now. Start Domovoi, or run Setup again");
            }
            if (!Directory.Exists(Paths.HostIn)) throw new InvalidOperationException("no " + Paths.HostIn);
            string id = Guid.NewGuid().ToString("N");
            var req = new Dictionary<string, object>();
            req["v"] = 1;
            req["verb"] = MemoryShare.Verb;
            req["memory_gb"] = gb;
            req["restart"] = restart;
            string reqFile = Paths.RequestFile(id), respFile = Paths.ResponseFile(id);
            Json.WriteFile(reqFile, req);
            o.LogOnly("asked DomovoiHost for a memory limit of " + Inv.S(gb) + " GB" + (restart ? " and a restart" : ""));
            Dictionary<string, object> resp;
            try
            {
                // DomovoiHost answers between its other steps (every few
                // seconds; longer while it brings Domovoi up).
                DateTime until = DateTime.UtcNow.AddSeconds(120);
                while (!File.Exists(respFile))
                {
                    if (DateTime.UtcNow > until) throw new InvalidOperationException(Paths.ServiceName + " did not answer");
                    Thread.Sleep(300);
                }
                Thread.Sleep(200);
                resp = Steps.ReadHostFile(respFile);
            }
            finally
            {
                try { File.Delete(reqFile); } catch (IOException) { }
            }
            if (resp == null) throw new InvalidOperationException("no answer from " + Paths.ServiceName);
            if (Json.Str(resp, "error") == "unknown request")
                throw new InvalidOperationException("this PC's DomovoiHost is older than this tray: run the newest Domovoi Setup once");
            if (Json.Bool(resp, "ok") != true) throw new InvalidOperationException(Json.Str(resp, "error") ?? "DomovoiHost refused it");
            string r = Json.Str(resp, "restart") ?? "none";
            o.Kv("memory_gb", Inv.S(gb));
            o.Kv("restart", r);
            o.Say("the memory limit is now " + Inv.S(gb) + " GB" + (r == "started" ? "; Domovoi is restarting to use it" : r == "busy" ? "; the restart waits: an update or restart of Domovoi is running" : r == "not_running" ? "; Domovoi isn't running, so it starts with it" : ""));
            if (r == "busy") return MemoryShare.ExitRestartWaits;
            if (r == "not_running") return MemoryShare.ExitNotRunning;
            return MemoryShare.ExitSaved;
        }
    }
}
