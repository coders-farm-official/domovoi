// What the tray icon says about Domovoi, from sources that need no
// password: the DomovoiHost service's state (readable by any user), the
// dashboard's open /api/health (status, db_reachable, domovoi_reachable,
// core_alive) and the core's open /v1/alive. Nothing new is asked of the
// server. Status.Decide is pure (the tests feed it facts); Probe gathers
// the facts.

using System;
using System.Collections.Generic;
using System.IO;
using System.ServiceProcess;
using System.Text;

namespace Domovoi.Windows.Tray
{
    public enum ServiceFact { Running, Starting, Stopping, Stopped, NotInstalled, Unknown, NotChecked }

    public enum WebFact { Ok, Degraded, NoAnswer }

    public sealed class Facts
    {
        public ServiceFact Service = ServiceFact.Unknown;
        public WebFact Web = WebFact.NoAnswer;
        public bool DbReachable, CoreReachable;
        public bool? CoreAlive;     // the web's view, else the core's own /v1/alive
        // WSL itself (common/WslOutage.cs): null when not looked at. Never
        // wsl.exe: only reads any user may make.
        public WslFacts Wsl;
        // wsl.exe's version when the tray last saw Domovoi up (TrayApp
        // keeps it); another one now means Windows updated WSL.
        public string WslVersionWhenUp;
        // How the last Setup went, as DomovoiHost tells the tray
        // (host\out\setup.json, common\WindowsSide.cs SetupOutcome); null
        // when it hasn't said.
        public SetupOutcome Setup;
        // Something that isn't Domovoi answered on one of its ports
        // (common\HouseDoor.cs): nothing was sent to it or taken from it.
        public bool Intruder;
        // DomovoiHost says WSL isn't in mirrored mode (NetworkMode.cs).
        public bool NetworkWrong;
    }

    public enum TrayState { Running, Starting, Stopped, Problem }

    public sealed class Verdict
    {
        public TrayState State;
        public string Line;          // "Domovoi is running": the tooltip and the menu's first line
        public string Detail;        // a second line for the menu, or null
        public bool Up { get { return State == TrayState.Running; } }
        public bool Settled { get { return State != TrayState.Starting; } }
    }

    public static class Status
    {
        // How long Domovoi may take to come up (after a restart, an update,
        // or the PC starting) before the icon says something is wrong.
        public static readonly TimeSpan DefaultGrace = TimeSpan.FromMinutes(10);

        // notReadySince: when the tray first saw Domovoi not ready in this
        // stretch (or started looking); now: the time of these facts.
        public static Verdict Decide(Facts f, DateTime notReadySince, DateTime now, TimeSpan grace)
        {
            // A Setup that didn't finish while Domovoi kept running on what it
            // had (2026-11-16: the icon said only "running" while every
            // update since failed): the menu's second line says so.
            string setup = f.Setup != null ? f.Setup.MenuLine() : null;
            // Its relay would read as another program, so this is asked first.
            if (f.NetworkWrong && f.Service != ServiceFact.Stopped && f.Service != ServiceFact.Stopping)
                return V(TrayState.Problem, NetworkMode.Problem, NetworkMode.WhatToDo);
            if (f.Intruder)
                return V(TrayState.Problem, "Another program is using Domovoi's port", "Restart this PC. If this stays, a program here uses port 6369 or 6370.");
            if (f.Web == WebFact.Ok)
                return V(TrayState.Running, "Domovoi is running", setup);
            // WSL went away under Domovoi (incident 2026-11-10: Windows
            // Update installed a new WSL). DomovoiHost waits for it and
            // starts Domovoi again; say so instead of "stopped" or "a
            // problem". A DomovoiHost someone stopped is still "stopped".
            Verdict wsl = WslVerdict(f, notReadySince, now, grace);
            if (wsl != null) return wsl;
            switch (f.Service)
            {
                case ServiceFact.Stopped:
                    return V(TrayState.Stopped, "Domovoi is stopped", "Restart Domovoi below starts it again.");
                case ServiceFact.Stopping:
                    return V(TrayState.Starting, "Domovoi is stopping", null);
                case ServiceFact.Starting:
                    return V(TrayState.Starting, "Domovoi is starting", "This can take a few minutes.");
                case ServiceFact.NotInstalled:
                    if (f.Web == WebFact.NoAnswer && f.CoreAlive != true)
                        return V(TrayState.Stopped, "Domovoi isn't installed on this PC", "Its service (DomovoiHost) isn't here.");
                    break;
            }
            string why = Why(f);
            if (now - notReadySince < grace)
                return V(TrayState.Starting, "Domovoi is starting or updating", "This can take a few minutes.");
            return V(TrayState.Problem, "Domovoi has a problem", setup ?? why);
        }

        static Verdict WslVerdict(Facts f, DateTime notReadySince, DateTime now, TimeSpan grace)
        {
            // A stopped host is never "starting again": since DomovoiHost
            // depends on no service, a WSL update no longer stops it, so a
            // stopped one was stopped on purpose (or failed, and the SCM
            // starts it: "stopped" until then is the truth) (review
            // 2026-11-10).
            if (f.Wsl == null || f.Service == ServiceFact.NotInstalled || f.Service == ServiceFact.NotChecked
                || f.Service == ServiceFact.Stopped || f.Service == ServiceFact.Stopping) return null;
            bool updated = WslOutage.Updated(f.Wsl, f.WslVersionWhenUp);
            bool down = WslOutage.Gone(f.Wsl);
            // A new WSL that is back: Domovoi is coming up again, for at
            // most twice the usual grace, then the usual words.
            if (!down && !(updated && now - notReadySince < grace + grace)) return null;
            return V(TrayState.Starting, updated ? WslOutage.UpdatedMessage : WslOutage.StoppedMessage,
                "Rooms and phones reconnect by themselves once it is back.");
        }

        static string Why(Facts f)
        {
            if (f.Web == WebFact.NoAnswer)
                return f.CoreAlive == true ? "The dashboard isn't answering." : "Nothing is answering.";
            if (!f.DbReachable) return "Its database isn't answering.";
            if (f.CoreAlive == false) return "The voice service isn't running.";
            return "The voice service isn't answering properly.";
        }

        static Verdict V(TrayState s, string line, string detail)
        {
            return new Verdict { State = s, Line = line, Detail = detail };
        }
    }

    // Since when Domovoi has been up but not answering: the grace counts
    // from the first poll that saw the service running (or the tray
    // starting) without a healthy dashboard, never from a stop before it.
    public sealed class ReadyClock
    {
        DateTime? since;

        public DateTime Since(Facts f, DateTime now)
        {
            bool waiting = f.Web != WebFact.Ok
                && (f.Service == ServiceFact.Running || f.Service == ServiceFact.Unknown || f.Service == ServiceFact.NotChecked || f.Service == ServiceFact.NotInstalled);
            if (!waiting) { since = null; return now; }
            if (since == null) since = now;
            return since.Value;
        }
    }

    // "Another program has the port" is said only after two polls running
    // saw it: one sighting is not worth telling a household.
    public sealed class SeenTwice
    {
        bool last;

        public bool Confirm(bool now)
        {
            bool twice = now && last;
            last = now;
            return twice;
        }
    }

    // When to tell the household (a Windows notification): Domovoi went
    // down, or came back. Not on every poll, not while it is starting, not
    // when the tray itself starts.
    public sealed class Notifier
    {
        bool? lastUp;

        // The notification for this verdict, or null.
        public string[] Next(Verdict v)
        {
            if (!v.Settled) return null;
            bool? was = lastUp;
            lastUp = v.Up;
            if (was == null || was.Value == v.Up) return null;
            if (v.Up) return new[] { "Domovoi is running again", "Rooms and phones can reach it." };
            if (v.State == TrayState.Stopped) return new[] { v.Line, "Rooms and phones can't reach it until it starts again." };
            return new[] { v.Line, v.Detail ?? "Rooms and phones may not reach it." };
        }
    }

    // The facts, gathered. Every call has a short timeout; nothing here
    // carries a credential.
    public sealed class Probe
    {
        readonly string serviceName, webUrl, coreUrl;

        public Probe(string serviceName, string webUrl, string coreUrl)
        {
            this.serviceName = serviceName;
            this.webUrl = Loopback(webUrl.TrimEnd('/'));
            this.coreUrl = Loopback(coreUrl.TrimEnd('/'));
        }

        public Facts Gather()
        {
            var f = new Facts();
            f.Service = ServiceState(serviceName);
            // The dashboard asks the core before it answers, and a refused
            // connection on Windows takes about two seconds per try: give it
            // time to say "degraded" rather than counting it as silent.
            Dictionary<string, object> health = GetJson(webUrl + "/api/health", HealthTimeoutMs, ref f.Intruder);
            if (health != null)
            {
                f.DbReachable = Json.Bool(health, "db_reachable") == true;
                f.CoreReachable = Json.Bool(health, "domovoi_reachable") == true;
                f.CoreAlive = Json.Bool(health, "core_alive");
                f.Web = Json.Str(health, "status") == "ok" ? WebFact.Ok : WebFact.Degraded;
            }
            if (f.CoreAlive == null) f.CoreAlive = GetJson(coreUrl + "/v1/alive", 4000, ref f.Intruder) != null;
            if (f.Web != WebFact.Ok) f.Wsl = WslOutage.Look(Paths.WslExe);
            f.Setup = ReadSetup(Path.Combine(Paths.HostOut, SetupOutcome.TrayFile));
            f.NetworkWrong = !HouseDoor.Developer && NetworkMode.WrongNow();
            return f;
        }

        // DomovoiHost's word on the last Setup, or null (no file, one this
        // account can't read, or not one).
        public static SetupOutcome ReadSetup(string path)
        {
            try
            {
                var fi = new FileInfo(path);
                if (!fi.Exists || fi.Length > 4096) return null;
                return SetupOutcome.FromJson(Json.ParseObject(File.ReadAllText(fi.FullName, Encoding.UTF8)));
            }
            catch (IOException) { return null; }
            catch (UnauthorizedAccessException) { return null; }
            catch (FormatException) { return null; }
            catch (ArgumentException) { return null; }
            catch (InvalidOperationException) { return null; }
        }

        // The server identity the dashboard reports (the open /api/health:
        // fingerprint and public key), or null when it doesn't answer.
        public static ServerKey ServerIdentity(string webUrl)
        {
            bool intruder = false;
            Dictionary<string, object> health = GetJson(Loopback(webUrl.TrimEnd('/')) + "/api/health", HealthTimeoutMs, ref intruder);
            return ServerKey.From(Json.Obj(health, "identity"));
        }

        public static ServiceFact ServiceState(string name)
        {
            if (string.IsNullOrEmpty(name)) return ServiceFact.NotChecked;
            try
            {
                using (var sc = new ServiceController(name))
                {
                    switch (sc.Status)
                    {
                        case ServiceControllerStatus.Running: return ServiceFact.Running;
                        case ServiceControllerStatus.StartPending:
                        case ServiceControllerStatus.ContinuePending: return ServiceFact.Starting;
                        case ServiceControllerStatus.StopPending:
                        case ServiceControllerStatus.PausePending: return ServiceFact.Stopping;
                        case ServiceControllerStatus.Stopped:
                        case ServiceControllerStatus.Paused: return ServiceFact.Stopped;
                    }
                }
            }
            catch (InvalidOperationException e)
            {
                // 1060: no such service.
                var w = e.InnerException as System.ComponentModel.Win32Exception;
                if (w != null && w.NativeErrorCode == 1060) return ServiceFact.NotInstalled;
                return ServiceFact.Unknown;
            }
            catch (System.ComponentModel.Win32Exception) { return ServiceFact.Unknown; }
            return ServiceFact.Unknown;
        }

        // A JSON object from an open GET, or null for no answer at all
        // (any HTTP answer with a JSON object counts, whatever its status).
        public const int HealthTimeoutMs = 12000;

        // http://localhost:N as http://127.0.0.1:N: Domovoi listens on IPv4,
        // and Windows tries ::1 first, about two seconds lost on every poll.
        public static string Loopback(string url)
        {
            Uri u;
            if (!Uri.TryCreate(url, UriKind.Absolute, out u) || !string.Equals(u.Host, "localhost", StringComparison.OrdinalIgnoreCase)) return url;
            var b = new UriBuilder(u) { Host = "127.0.0.1" };
            return b.Uri.GetLeftPart(UriPartial.Authority) + u.PathAndQuery.TrimEnd('/');
        }

        // intruder: set when what answered isn't Domovoi (never cleared).
        static Dictionary<string, object> GetJson(string url, int timeoutMs, ref bool intruder)
        {
            DoorReply r = HouseDoor.Send("GET", url, null, null, timeoutMs, 64 * 1024);
            if (r == null) return null;
            if (r.Refused) { intruder = true; return null; }
            try { return Json.ParseObject(r.Body) ?? new Dictionary<string, object>(); }
            catch (FormatException) { return new Dictionary<string, object>(); }
            catch (ArgumentException) { return new Dictionary<string, object>(); }
            catch (InvalidOperationException) { return new Dictionary<string, object>(); }
        }
    }
}
