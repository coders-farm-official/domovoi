// JSON over this PC's loopback to the Domovoi core, for the Windows
// update's state and results (domovoi/windows_side.py; the core answers
// these routes to a loopback peer only, and refuses any request carrying a
// forwarding header). Sent only to Domovoi itself (HouseDoor.cs), never
// through a proxy, never following a redirect.

using System;
using System.Collections.Generic;
using System.Text;

namespace Domovoi.Windows
{
    public sealed class JsonReply
    {
        public int Status;
        public Dictionary<string, object> Body = new Dictionary<string, object>();
    }

    public static class Loopback
    {
        public const string Core = "http://127.0.0.1:6370";
        public const string StatePath = "/v1/windows/update";
        public const string ResultPath = "/v1/windows/update/result";
        public const string ClaimPath = "/v1/windows/update/claim";

        // Null when nothing answered at all, or what answered isn't Domovoi
        // (HouseDoor.cs: then nothing was sent).
        public static JsonReply Send(string method, string url, string json, int timeoutMs)
        {
            DoorReply r = HouseDoor.Send(method, url, json, new[] { "X-Requested-With", "DomovoiTray" }, timeoutMs, 256 * 1024);
            if (r == null || r.Refused) return null;
            var reply = new JsonReply { Status = r.Status };
            try { reply.Body = Json.ParseObject(r.Body) ?? new Dictionary<string, object>(); }
            catch (FormatException) { }
            catch (ArgumentException) { }
            catch (InvalidOperationException) { }
            return reply;
        }

        // A JSON string.
        public static string Quote(string s)
        {
            var sb = new StringBuilder("\"");
            foreach (char c in s ?? "")
            {
                if (c == '"' || c == '\\') sb.Append('\\').Append(c);
                else if (c < ' ') sb.Append("\\u").Append(((int)c).ToString("x4", System.Globalization.CultureInfo.InvariantCulture));
                else sb.Append(c);
            }
            return sb.Append('"').ToString();
        }
    }

    // The core's answer to GET /v1/windows/update, as the tray and the
    // helper read it.
    public sealed class UpdateState
    {
        public string Installed, InstalledCommit;     // the Windows side DomovoiHost reported
        public string TargetTag, TargetVersion, TargetCommit;
        public bool StepNeeded;
        public string WhyNot;                          // internet_off, no_release, up_to_date, ...
        public string Internet;
        public string Channel;
        public bool LinuxBusy;
        public string LastUpdateStarted, LastUpdateStatus, LastUpdateError;
        public string RequestId;
        public bool RequestOnThisPc, RequestClaimed, RequestAfterLinux;

        public static UpdateState From(Dictionary<string, object> d)
        {
            if (d == null || Json.Int(d, "schema") != 1) return null;
            var s = new UpdateState();
            Dictionary<string, object> w = Json.Obj(d, "windows"), t = Json.Obj(d, "target"), l = Json.Obj(d, "linux"), r = Json.Obj(d, "request");
            if (w != null) { s.Installed = Json.Str(w, "version"); s.InstalledCommit = Json.Str(w, "build_commit"); }
            if (t != null) { s.TargetTag = Json.Str(t, "tag"); s.TargetVersion = Json.Str(t, "version"); s.TargetCommit = Json.Str(t, "commit"); }
            s.StepNeeded = Json.Bool(d, "step_needed") == true;
            s.WhyNot = Json.Str(d, "why_not");
            s.Internet = Json.Str(d, "internet");
            s.Channel = Json.Str(d, "channel");
            if (l != null)
            {
                s.LinuxBusy = Json.Bool(l, "busy") == true;
                Dictionary<string, object> lu = Json.Obj(l, "last_update");
                if (lu != null)
                {
                    s.LastUpdateStarted = Json.Str(lu, "started_at");
                    s.LastUpdateStatus = Json.Str(lu, "status");
                    s.LastUpdateError = Json.Str(lu, "error");
                }
            }
            if (r != null)
            {
                s.RequestId = Json.Str(r, "id");
                s.RequestOnThisPc = Json.Bool(r, "on_this_pc") == true;
                s.RequestClaimed = Json.Bool(r, "claimed") == true;
                s.RequestAfterLinux = Json.Bool(r, "after_linux") == true;
            }
            if (s.TargetTag != null && !ReleaseNames.IsTag(s.TargetTag)) { s.TargetTag = null; s.StepNeeded = false; }
            return s;
        }
    }
}
