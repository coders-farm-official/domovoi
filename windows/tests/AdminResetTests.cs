// "Reset the admin password..." (common\AdminReset.cs, helper\AdminResetStep.cs):
// the code and its hash against admin-reset-vectors.json (domovoi/tests/
// test_admin_reset.py reads the same), the request and its age, what arm's
// answer means, when the helper refuses, and that the code is nobody's text.

using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Windows.Forms;
using Domovoi.Windows;
using Domovoi.Windows.Helper;
using Domovoi.Windows.Tray;

static partial class Tests
{
    static void AdminResetTests()
    {
        Run("reset: codes, their display and hashes match the shared vectors", delegate
        {
            string path = Path.GetFullPath(Path.Combine(
                Path.GetDirectoryName(typeof(Tests).Assembly.Location), @"..\..\tests\admin-reset-vectors.json"));
            Dictionary<string, object> doc = Json.ParseObject(File.ReadAllText(path));
            Eq(AdminReset.Alphabet, Json.Str(doc, "alphabet"), "alphabet");
            var rows = Json.ObjList(doc, "vectors");
            True(rows.Count >= 4, "vectors read");
            foreach (var row in rows)
            {
                string code = Json.Str(row, "code");
                Eq(Json.Str(row, "display"), AdminReset.Display(code), "display " + code);
                Eq(Json.Str(row, "sha256"), AdminReset.Hash(code), "hash " + code);
            }
        });

        Run("reset: a new code is 12 characters of the alphabet, and not the last one", delegate
        {
            var seen = new HashSet<string>();
            for (int i = 0; i < 200; i++)
            {
                string c = AdminReset.NewCode();
                Eq(AdminReset.CodeLength, c.Length, "length");
                True(c.All(ch => AdminReset.Alphabet.IndexOf(ch) >= 0), "alphabet: " + c);
                True(seen.Add(c), "repeated");
            }
        });

        Run("reset: the request carries the hash, never the code", delegate
        {
            var at = new DateTime(2027, 1, 5, 10, 0, 0, DateTimeKind.Utc);
            string code = "K7M4QX2P9TRA";
            var req = AdminReset.Request(AdminReset.Hash(code), at);
            string text = Json.Serialize(req);
            True(!text.Contains(code) && !text.Contains(AdminReset.Display(code)), "no code");
            Eq("reset-admin", Json.Str(req, "verb"), "verb");
            string why;
            Eq(AdminReset.Hash(code), AdminReset.CheckRequest(Json.ParseObject(text), at.AddSeconds(90), out why), "fresh");
        });

        Run("reset: an old, future or malformed request is refused", delegate
        {
            var at = new DateTime(2027, 1, 5, 10, 0, 0, DateTimeKind.Utc);
            var req = AdminReset.Request(AdminReset.Hash("K7M4QX2P9TRA"), at);
            string why;
            True(AdminReset.CheckRequest(req, at.AddMinutes(2).AddSeconds(1), out why) == null, "too old");
            True(AdminReset.CheckRequest(req, at.AddMinutes(-1), out why) == null, "from the future");
            var bad = new Dictionary<string, object>(req);
            bad["code_sha256"] = "K7M4QX2P9TRA";
            True(AdminReset.CheckRequest(bad, at, out why) == null, "not a hash");
            bad = new Dictionary<string, object>(req);
            bad.Remove("asked_at");
            True(AdminReset.CheckRequest(bad, at, out why) == null, "no time");
        });

        Run("reset: arm runs as domovoi, from its folder, with the venv's python and no code in its arguments", delegate
        {
            SeqEq(new[] { "-d", "domovoi", "-u", "domovoi", "--cd", "/opt/domovoi", "--exec",
                          "/opt/domovoi/.venv/bin/python", "-m", "domovoi.admin_reset", "arm" },
                AdminReset.ArmArgs("domovoi"), "args");
        });

        Run("reset: only a clean armed or not_set_up counts", delegate
        {
            string why;
            Eq(AdminReset.Armed, AdminReset.Outcome(false, 0, "armed\n", "", out why), "armed");
            Eq(AdminReset.NotSetUp, AdminReset.Outcome(false, 0, "not_set_up\n", "", out why), "not set up");
            True(AdminReset.Outcome(false, 1, "error\n", "admin reset: OperationalError", out why) == null, "a database error");
            Eq(AdminReset.Failed, why, "is a failure, not 'not set up'");
            True(AdminReset.Outcome(false, 1, "armed", "", out why) == null, "a non-zero exit");
            True(AdminReset.Outcome(true, -1, "armed", "", out why) == null, "timed out");
            True(AdminReset.Outcome(false, 0, "armed extra", "", out why) == null, "not well formed");
            True(AdminReset.Outcome(false, 1, "", "No module named domovoi.admin_reset", out why) == null, "older house");
            Eq(AdminReset.UpdateFirst, why, "says to update");
        });

        Run("reset: the helper's reading of DomovoiHost's answer", delegate
        {
            var resp = new Dictionary<string, object> { { "ok", true }, { "result", "armed" } };
            True(AdminResetStep.Said(resp) == null, "armed");
            resp["result"] = "not_set_up";
            Eq(AdminReset.NoPassword, AdminResetStep.Said(resp), "no password yet");
            resp.Remove("result");
            Eq(AdminReset.Failed, AdminResetStep.Said(resp), "ok without a result");
            Eq(AdminReset.UpdateFirst, AdminResetStep.Said(new Dictionary<string, object> { { "ok", false }, { "error", "unknown request" } }), "older host");
            Eq(AdminReset.Failed, AdminResetStep.Said(null), "no answer");
        });

        Run("reset: refused while Windows holds the port or the network isn't mirrored", delegate
        {
            Eq(AdminReset.PortTaken, AdminReset.Refusal(true, "mirrored"), "port");
            Eq(AdminReset.NotRunning, AdminReset.Refusal(false, null), "unknown mode");
            True(AdminReset.Refusal(false, "nat") != null, "nat");
            True(AdminReset.Refusal(false, "virtioproxy") != null, "virtioproxy");
            True(AdminReset.Refusal(false, "mirrored") == null, "mirrored");
        });

        Run("reset: DomovoiHost refuses during an update, and arm is not run", delegate
        {
            var at = new DateTime(2027, 1, 5, 10, 0, 0, DateTimeKind.Utc);
            var req = AdminReset.Request(AdminReset.Hash("K7M4QX2P9TRA"), at);
            int ran = 0;
            var lines = new List<string>();
            Func<byte[], ArmReply> arm = delegate { ran++; return new ArmReply { Stdout = "armed\n" }; };
            foreach (string state in new[] { "active", "activating", null })
            {
                var resp = AdminReset.Answer(req, at, true, () => "mirrored", () => state, arm, lines.Add);
                Eq(false, Json.Bool(resp, "ok") == true, "refused while " + state);
                Eq(AdminReset.Updating, Json.Str(resp, "error"), "says so");
            }
            Eq(0, ran, "arm never ran");
            var ok = AdminReset.Answer(req, at, true, () => "mirrored", () => "inactive", arm, lines.Add);
            Eq(AdminReset.Armed, Json.Str(ok, "result"), "idle: armed");
            Eq(1, ran, "ran once");
            Eq(AdminReset.NotRunning, Json.Str(AdminReset.Answer(req, at, false, () => "mirrored", () => "inactive", arm, lines.Add), "error"), "not running");
            True(Json.Str(AdminReset.Answer(req, at, true, () => "nat", () => "inactive", arm, lines.Add), "error") != null, "nat");
            Eq(1, ran, "neither ran arm");
        });

        Run("reset: any failure while arming is answered with the plain sentence", delegate
        {
            var at = new DateTime(2027, 1, 5, 10, 0, 0, DateTimeKind.Utc);
            string hash = AdminReset.Hash("K7M4QX2P9TRA");
            var lines = new List<string>();
            var resp = AdminReset.Answer(AdminReset.Request(hash, at), at, true, () => "mirrored", () => "inactive",
                delegate { throw new InvalidOperationException("secret detail " + hash); }, lines.Add);
            Eq(false, Json.Bool(resp, "ok") == true, "not ok");
            Eq(AdminReset.Failed, Json.Str(resp, "error"), "plain");
            True(lines.Count == 1 && lines[0].Contains("InvalidOperationException") && !lines[0].Contains(hash), "only the type is logged");
        });

        Run("reset: the helper shows only sentences it knows", delegate
        {
            var resp = new Dictionary<string, object> { { "ok", false }, { "error", "Call this number to finish." } };
            Eq(AdminReset.Failed, AdminResetStep.Said(resp), "unknown text");
            resp["error"] = AdminReset.Updating;
            Eq(AdminReset.Updating, AdminResetStep.Said(resp), "known");
        });

        Run("reset: the code window draws the code, and no control holds it as text", delegate
        {
            using (var w = new AdminResetWindow("K7M4QX2P9TRA", new DateTime(2027, 1, 5, 10, 15, 0)))
            {
                var all = new List<Control> { w };
                for (int i = 0; i < all.Count; i++) all.AddRange(all[i].Controls.Cast<Control>());
                True(all.Count > 3, "controls walked");
                foreach (Control c in all)
                {
                    string words = (c.Text ?? "") + "|" + (c.AccessibleName ?? "") + "|" + (c.AccessibleDescription ?? "") + "|" + c.Name;
                    True(!words.Contains("K7M4") && !words.Contains("QX2P") && !words.Contains("9TRA"), "in " + c.GetType().Name + ": " + words);
                }
            }
        });

        Run("reset: the helper verb takes no arguments, and the tray passes none", delegate
        {
            Eq("reset-admin", Admin.ResetAdminArguments, "verb");
            new Domovoi.Windows.Helper.Args(new[] { Admin.ResetAdminArguments });
            True(TrayApp.ResetOutcome(null, 0) == null, "done");
            True(TrayApp.ResetOutcome(null, 1) == null, "the helper said why");
            Eq(AdminReset.UpdateFirst, TrayApp.ResetOutcome(null, 2), "an older helper");
            True(TrayApp.ResetOutcome("cancelled", -1) == null, "said no to Windows");
            True(TrayApp.ResetOutcome("Windows didn't start it", -1) != null, "said");
        });
    }
}
