// "Reset the admin password..." on Windows (domovoi/admin_reset.py is the
// house's side). The tray runs `DomovoiSetupHelper.exe reset-admin` after
// Windows' permission prompt; the helper makes a one-time code, sends only
// its SHA-256 to DomovoiHost (verb below, in host\in, which administrators
// alone can write), and DomovoiHost hands that to
// `python -m domovoi.admin_reset arm` on stdin. The code itself is shown on
// screen and never written down, sent or logged. The password stays as it
// is until the code and a new one are typed into the dashboard on this PC.
//
// The words, the request, its checks and the answers are here so the tests
// hold both ends to the same ones.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Security.Cryptography;
using System.Text;

namespace Domovoi.Windows
{
    // What running `arm` came to.
    public sealed class ArmReply
    {
        public bool TimedOut;
        public int ExitCode;
        public string Stdout, Stderr;
    }

    public static class AdminReset
    {
        public const string Verb = "reset-admin";
        // Crockford's base 32, as satellite setup codes: no I, L, O or U.
        public const string Alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";
        public const int CodeLength = 12;               // 60 bits
        public const int CodeMinutes = 15;              // admin_reset.TTL_SEC
        public static readonly TimeSpan MaxRequestAge = TimeSpan.FromMinutes(2);
        static readonly TimeSpan Skew = TimeSpan.FromSeconds(5);

        public const string Armed = "armed", NotSetUp = "not_set_up";

        public const string NotRunning = "Domovoi isn't running yet. Wait a minute, or choose Restart Domovoi.";
        public const string NoPassword = "No admin password has been set yet. Run Domovoi Setup again to see your setup code.";
        public const string UpdateFirst = "Update Domovoi first, then try again.";
        public const string Updating = "Domovoi is updating. Try again when it has finished.";
        public const string PortTaken = "Another program on this PC is answering in Domovoi's place. Restart this PC, then try again.";
        public const string Failed = "Domovoi couldn't start the password reset. Wait a minute, then try again.";

        public static string NewCode()
        {
            var bytes = new byte[CodeLength];
            using (var rng = RandomNumberGenerator.Create()) rng.GetBytes(bytes);
            var sb = new StringBuilder(CodeLength);
            foreach (byte b in bytes) sb.Append(Alphabet[b & 31]);     // 32 divides 256: no bias
            return sb.ToString();
        }

        public static string Display(string code)
        {
            return code.Substring(0, 4) + "-" + code.Substring(4, 4) + "-" + code.Substring(8);
        }

        public static string Hash(string code)
        {
            using (var sha = SHA256.Create()) return Sha256.Hex(sha.ComputeHash(Encoding.ASCII.GetBytes(code)));
        }

        public static Dictionary<string, object> Request(string codeHash, DateTime utc)
        {
            return new Dictionary<string, object>
            {
                { "v", 1 }, { "verb", Verb }, { "code_sha256", codeHash },
                { "asked_at", utc.ToString("yyyy-MM-ddTHH:mm:ssZ", CultureInfo.InvariantCulture) },
            };
        }

        // DomovoiHost's check of a request: the code's hash, or null and why.
        // A request file left from before (the service restarted) is too old
        // to act on.
        public static string CheckRequest(Dictionary<string, object> d, DateTime utc, out string why)
        {
            why = "bad request";
            string hash = Json.Str(d, "code_sha256");
            DateTime asked;
            if (!Sha256.IsHex(hash)) return null;
            if (!DateTime.TryParseExact(Json.Str(d, "asked_at"), "yyyy-MM-ddTHH:mm:ssZ", CultureInfo.InvariantCulture,
                    DateTimeStyles.AdjustToUniversal | DateTimeStyles.AssumeUniversal, out asked)) return null;
            if (utc - asked > MaxRequestAge || asked - utc > Skew)
            {
                why = "the request is out of date";
                return null;
            }
            why = null;
            return hash;
        }

        // A module of its own: an older domovoi.main ignores an unknown flag
        // and would start a second core.
        public static string[] ArmArgs(string distro)
        {
            return new[] { "-d", distro, "-u", "domovoi", "--cd", "/opt/domovoi", "--exec",
                           "/opt/domovoi/.venv/bin/python", "-m", "domovoi.admin_reset", "arm" };
        }

        // DomovoiHost's whole answer to a request. The checks come first, in
        // order; only then is `arm` run. Any failure at all is answered,
        // with the plain sentence, and only its type is logged.
        public static Dictionary<string, object> Answer(Dictionary<string, object> request, DateTime utc, bool running,
            Func<string> networkMode, Func<string> updateState, Func<byte[], ArmReply> arm, Action<string> log)
        {
            var resp = new Dictionary<string, object> { { "ok", false } };
            try
            {
                string why;
                string hash = CheckRequest(request, utc, out why);
                // A wsl.exe -d would start a stopped distro: only while it runs.
                if (hash != null) why = !running ? NotRunning : Refusal(false, networkMode());
                if (why == null && !HardwareLimits.UpdateIdle(updateState())) why = Updating;
                if (why == null)
                {
                    ArmReply r = arm(Encoding.ASCII.GetBytes(hash + "\n"));
                    string result = Outcome(r.TimedOut, r.ExitCode, r.Stdout, r.Stderr, out why);
                    if (result != null)
                    {
                        resp["ok"] = true;
                        resp["result"] = result;
                        log("reset-admin request: " + result);
                        return resp;
                    }
                }
                resp["error"] = why;
                log("reset-admin request refused: " + why);
            }
            catch (Exception e)
            {
                resp["error"] = Failed;
                log("reset-admin request failed: " + e.GetType().Name);
            }
            return resp;
        }

        // The sentences either end says. The helper shows nothing else: the
        // answer comes from a folder the service account can write.
        public static bool IsKnownMessage(string message)
        {
            return Array.IndexOf(new[]
            {
                NotRunning, NoPassword, UpdateFirst, Updating, PortTaken, Failed,
                NetworkMode.Problem + ". " + NetworkMode.WhatToDo,
            }, message) >= 0;
        }

        // What `arm` answered: Armed or NotSetUp, else null and why. Only a
        // clean, well-formed "armed" counts.
        public static string Outcome(bool timedOut, int exitCode, string stdout, string stderr, out string why)
        {
            why = null;
            string word = (stdout ?? "").Trim();
            if (!timedOut && exitCode == 0 && (word == Armed || word == NotSetUp)) return word;
            why = !timedOut && (stderr ?? "").Contains("No module named") ? UpdateFirst : Failed;
            return null;
        }

        // Why the helper won't start a reset on this PC, or null. A code must
        // never be typed into another program's page, and in any network mode
        // but mirrored the dashboard can't tell this PC from another.
        public static string Refusal(bool portTaken, string networkMode)
        {
            if (portTaken) return PortTaken;
            if (networkMode == null) return NotRunning;
            if (networkMode != NetworkMode.Needed) return NetworkMode.Problem + ". " + NetworkMode.WhatToDo;
            return null;
        }
    }
}
