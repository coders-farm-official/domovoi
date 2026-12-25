// The tray's tests (windows/tray): the card helper's merge against the
// server's own output (card-goldens.json, made by
// domovoi/tests/test_windows_card_parity.py from overlay.write_overlay),
// the zip checks, the drive filter on a fake drive list, a whole card
// written into a folder that mimics a flashed boot partition, the setup
// network password fetched with the zip's one-time pass (a fake server, and
// a pretend dashboard on a loopback socket), the status
// rules, the network address pick, sign-in registration on an in-memory
// store, the command line, and the QR encoder. Nothing here touches a real
// drive, the registry, a service or the network beyond that loopback socket.

using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Text;
using Domovoi.Windows;
using Domovoi.Windows.Tray;

static partial class Tests
{
    static string GoldensPath()
    {
        string env = Environment.GetEnvironmentVariable("DOMOVOI_CARD_GOLDENS");
        if (!string.IsNullOrEmpty(env)) return env;
        // windows\build\obj\DomovoiWindowsTests.exe -> windows\tests\card-goldens.json
        string exeDir = Path.GetDirectoryName(typeof(Tests).Assembly.Location);
        return Path.GetFullPath(Path.Combine(exeDir, @"..\..\tests\card-goldens.json"));
    }

    static Dictionary<string, object> goldens;

    static Dictionary<string, object> Goldens()
    {
        if (goldens == null) goldens = Json.ParseObject(File.ReadAllText(GoldensPath(), Encoding.ASCII));
        return goldens;
    }

    // The server's own signed zip (domovoi/tests/test_card_zip_signature.py).
    static Dictionary<string, object> SignatureVector()
    {
        string path = Path.Combine(Path.GetDirectoryName(GoldensPath()), "card-signature.json");
        return Json.ParseObject(File.ReadAllText(path, Encoding.UTF8));
    }

    static byte[] B64(object o) { return Convert.FromBase64String((string)o); }

    static string Utf(byte[] b) { return new UTF8Encoding(false).GetString(b); }

    static string TempDir(string name)
    {
        string d = Path.Combine(Path.GetTempPath(), "domovoi-tray-tests", name + "-" + Guid.NewGuid().ToString("N").Substring(0, 8));
        Directory.CreateDirectory(d);
        return d;
    }

    static void TrayTests()
    {
        CardParity();
        CardZipChecks();
        CardDriveFilter();
        CardWrites();
        CardKeys();
        CardZipLimits();
        HouseDoorTests();
        TrayStatus();
        TrayAddresses();
        TrayStartup();
        TrayOptions();
        TrayQr();
        TrayMisc();
        try { Directory.Delete(Path.Combine(Path.GetTempPath(), "domovoi-tray-tests"), true); } catch (IOException) { } catch (UnauthorizedAccessException) { }
    }

    // -- parity with overlay.py ---------------------------------------------

    static void CardParity()
    {
        Run("card parity: the goldens are there and cover every input and setup", delegate
        {
            var g = Goldens();
            True(Json.ObjList(g, "cases").Count >= 50, "cases");
            True(Json.ObjList(g, "inputs").Count >= 17, "inputs");
            SeqEq(new[] { "portal", "portal-usb-mic", "usb" }, Json.Obj(g, "zips").Keys.OrderBy(k => k), "setups");
        });
        Run("card parity: the zip's config.txt and cmdline.txt give the block and the tokens", delegate
        {
            foreach (KeyValuePair<string, object> kv in Json.Obj(Goldens(), "zips"))
            {
                var z = (Dictionary<string, object>)kv.Value;
                string cfg = Utf(B64(z["config"])), cmd = Utf(B64(z["cmdline"]));
                Eq(cfg, BootText.BlockFromZip(cfg), kv.Key + " block");
                List<string> tokens = BootText.TokensFromZip(cmd);
                True(tokens != null && tokens.Contains(BootText.FirstrunToken), kv.Key + " tokens");
            }
            True(Utf(B64(((Dictionary<string, object>)Json.Obj(Goldens(), "zips")["usb"])["config"])).Contains("dtoverlay=dwc2,dr_mode=peripheral"), "usb: gadget overlay");
            True(Utf(B64(((Dictionary<string, object>)Json.Obj(Goldens(), "zips")["portal-usb-mic"])["cmdline"])).Contains("dwc_otg.speed=1"), "usb mic: full speed");
        });
        Run("card parity: every input gives the server's bytes (SHA-256, length, written or not)", delegate
        {
            var g = Goldens();
            var inputs = Json.ObjList(g, "inputs");
            var zips = Json.Obj(g, "zips");
            int n = 0;
            foreach (var c in Json.ObjList(g, "cases"))
            {
                var input = inputs[(int)Json.Long(c, "input")];
                var z = (Dictionary<string, object>)zips[Json.Str(c, "flags")];
                string block = BootText.BlockFromZip(Utf(B64(z["config"])));
                List<string> tokens = BootText.TokensFromZip(Utf(B64(z["cmdline"])));
                string what = Json.Str(c, "name") + " / " + Json.Str(c, "flags");
                bool changed;
                byte[] cfg = BootText.Apply(B64(input["config"]), true, t => BootText.EditConfig(t, block), out changed);
                Eq(Json.Bool(c, "config_written").Value, changed, what + ": config written");
                Eq(Json.Str(c, "config_sha256"), CardZip.Sha256Hex(cfg), what + ": config.txt bytes (" + Utf(cfg).Replace("\n", "\\n") + ")");
                Eq((long)Json.Long(c, "config_length"), (long)cfg.Length, what + ": config length");
                byte[] cmd = BootText.Apply(B64(input["cmdline"]), true, t => BootText.EditCmdline(t, tokens), out changed);
                Eq(Json.Bool(c, "cmdline_written").Value, changed, what + ": cmdline written");
                Eq(Json.Str(c, "cmdline_sha256"), CardZip.Sha256Hex(cmd), what + ": cmdline.txt bytes (" + Utf(cmd).Replace("\n", "\\n") + ")");
                Eq((long)Json.Long(c, "cmdline_length"), (long)cmd.Length, what + ": cmdline length");
                // Run again over its own output: nothing changes.
                byte[] again = BootText.Apply(cfg, true, t => BootText.EditConfig(t, block), out changed);
                True(!changed && again.SequenceEqual(cfg), what + ": config twice");
                again = BootText.Apply(cmd, true, t => BootText.EditCmdline(t, tokens), out changed);
                True(!changed && again.SequenceEqual(cmd), what + ": cmdline twice");
                n++;
            }
            True(n >= 50, "cases run");
        });
        Run("card parity: ap.json is the server's bytes (UTF-8, no BOM, LF)", delegate
        {
            var ap = Json.Obj(Goldens(), "ap_json");
            True(ApJson.Bytes(Json.Str(ap, "ssid"), Json.Str(ap, "psk")).SequenceEqual(B64(ap["bytes"])), "bytes");
        });
        Run("card parity: Python's whitespace, lines and UTF-8 replacement", delegate
        {
            SeqEq(new[] { "a", "b", "c", "d" }, BootText.PySplit("a\u00a0b\u2003c\u001fd "), "split on what str.split() splits on");
            Eq("x", BootText.PyStrip("\x1c\t x \u3000"), "strip");
            Eq("one", BootText.PyFirstLine("one\x0btwo"), "\\v ends a line");
            Eq("a\nb\nc", BootText.Read(Encoding.ASCII.GetBytes("a\r\nb\rc")), "universal newlines");
            Eq("caf\uFFFD!", Utf8.Decode(new byte[] { 0x63, 0x61, 0x66, 0xE9, 0x21 }), "one bad byte, one U+FFFD");
            Eq("\uFFFD(", Utf8.Decode(new byte[] { 0xC3, 0x28 }), "a lead without its continuation");
            Eq("\uFFFD", Utf8.Decode(new byte[] { 0xE2, 0x82 }), "a truncated sequence is one U+FFFD");
            Eq("\uFFFD\uFFFD", Utf8.Decode(new byte[] { 0xED, 0xA0 }), "a surrogate's bytes are two");
            Eq("\uD83D\uDE00", Utf8.Decode(new byte[] { 0xF0, 0x9F, 0x98, 0x80 }), "four bytes");
            Eq("\uFEFFx", Utf8.Decode(new byte[] { 0xEF, 0xBB, 0xBF, 0x78 }), "a BOM is kept, as Python's utf-8 keeps it");
        });
        Run("card parity: a zip whose additions aren't Domovoi's shape is refused", delegate
        {
            True(BootText.BlockFromZip("dtparam=x=1\n") == null, "no marker");
            True(BootText.BlockFromZip(BootText.Marker + "\n" + BootText.EndMarker) == null, "no final newline");
            True(BootText.BlockFromZip(BootText.Marker + "\r\nx=1\r\n" + BootText.EndMarker + "\r\n") == null, "CRLF");
            True(BootText.BlockFromZip(BootText.Marker + "\n#comment\n" + BootText.EndMarker + "\n") == null, "not a setting");
            True(BootText.TokensFromZip("quiet\n") == null, "no first-boot hook");
            True(BootText.TokensFromZip(BootText.FirstrunToken + "\nmore\n") == null, "two lines");
            True(BootText.TokensFromZip(BootText.FirstrunToken + "  x=1\n") == null, "doubled space");
        });
    }

    // -- the zip ----------------------------------------------------------

    sealed class ZipSpec
    {
        public string Transport = "portal", Board = "pi02w", Ssid = "Domovoi-Setup-3FA9";
        public int Schema = 1;
        public byte[] Payload = Encoding.ASCII.GetBytes("a payload, not really a tar");
        public string Sha = null;   // default: the payload's
        public string Flags = "portal";
        public List<KeyValuePair<string, byte[]>> Extra = new List<KeyValuePair<string, byte[]>>();
        public HashSet<string> Skip = new HashSet<string>();
        public bool Unsigned;       // no manifest, as a zip from before 1.6
    }

    // A stand-in for the house's Ed25519 key (the helper only verifies;
    // "card signature" below runs the real verifier over the server's own
    // signature): the "signature" is the message's SHA-256.
    static ServerKey TestKey(string fingerprint)
    {
        return new ServerKey
        {
            Fingerprint = fingerprint,
            Signed = delegate (byte[] message, byte[] sig) { return Convert.ToBase64String(sig) == Convert.ToBase64String(Sha(message)); },
        };
    }

    static byte[] Sha(byte[] b)
    {
        using (var h = System.Security.Cryptography.SHA256.Create()) return h.ComputeHash(b);
    }

    // What overlay.py's sign_card_zip adds, with TestKey's "signature".
    static void Sign(List<KeyValuePair<string, byte[]>> files, HashSet<string> skip)
    {
        var listed = new Dictionary<string, object>();
        foreach (var f in files)
            if (f.Key != "README.txt" && !skip.Contains(f.Key)) listed[f.Key] = CardZip.Sha256Hex(f.Value);
        byte[] manifest = Encoding.UTF8.GetBytes(Json.Serialize(new Dictionary<string, object> { { "schema", 1 }, { "files", listed } }));
        var message = new List<byte>(Encoding.ASCII.GetBytes(CardZip.SignContext));
        message.AddRange(manifest);
        files.Add(new KeyValuePair<string, byte[]>(CardZip.ManifestJson, manifest));
        files.Add(new KeyValuePair<string, byte[]>(CardZip.ManifestSig, Encoding.ASCII.GetBytes(Convert.ToBase64String(Sha(message.ToArray())) + "\n")));
    }

    static string MakeZip(string dir, ZipSpec s)
    {
        string path = Path.Combine(dir, "domovoi-satellite-overlay.zip");
        if (File.Exists(path)) File.Delete(path);
        var z = (Dictionary<string, object>)Json.Obj(Goldens(), "zips")[s.Flags];
        var files = new List<KeyValuePair<string, byte[]>>
        {
            new KeyValuePair<string, byte[]>("README.txt", Encoding.ASCII.GetBytes("Domovoi satellite overlay\n")),
            new KeyValuePair<string, byte[]>("config.txt", B64(z["config"])),
            new KeyValuePair<string, byte[]>("cmdline.txt", B64(z["cmdline"])),
            new KeyValuePair<string, byte[]>("userconf.txt", Encoding.ASCII.GetBytes("domovoi:$6$salt$hash\n")),
            new KeyValuePair<string, byte[]>("domovoi/firstrun.sh", Encoding.ASCII.GetBytes("#!/bin/sh\necho stage 1\n")),
            new KeyValuePair<string, byte[]>("domovoi/payload.tar.gz", s.Payload),
            new KeyValuePair<string, byte[]>("domovoi/payload.sha256", Encoding.ASCII.GetBytes((s.Sha ?? CardZip.Sha256Hex(s.Payload)) + "  payload.tar.gz\n")),
            new KeyValuePair<string, byte[]>("domovoi/build-info.json", Encoding.UTF8.GetBytes("{\n  \"schema\": " + Inv.S(s.Schema) + ",\n  \"board\": \"" + s.Board + "\",\n  \"mic_profile\": \"respeaker_2mic_hat_v2\",\n  \"built_at\": \"2026-10-16T21:04:11-0400\",\n  \"offline\": true\n}")),
            new KeyValuePair<string, byte[]>("domovoi/device-info.json", Encoding.UTF8.GetBytes("{\"domovoi_setup\": 1, \"setup_transport\": \"" + s.Transport + "\", \"ap_ssid\": " + (s.Transport == "portal" ? "\"" + s.Ssid + "\"" : "null") + "}")),
            new KeyValuePair<string, byte[]>("domovoi/server-identity.json", Encoding.UTF8.GetBytes("{\"fingerprint\": \"ab:cd\"}")),
        };
        files.AddRange(s.Extra);
        if (!s.Unsigned) Sign(files, s.Skip);
        WriteZip(path, files, s.Skip);
        return path;
    }

    static void WriteZip(string path, List<KeyValuePair<string, byte[]>> files, HashSet<string> skip)
    {
        if (File.Exists(path)) File.Delete(path);
        using (ZipArchive zip = ZipFile.Open(path, ZipArchiveMode.Create))
            foreach (var f in files)
            {
                if (skip.Contains(f.Key)) continue;
                using (Stream w = zip.CreateEntry(f.Key).Open()) w.Write(f.Value, 0, f.Value.Length);
            }
    }

    // Opened and checked, as the wizard does before it writes anything.
    static CardPackage Checked(string path)
    {
        CardPackage p = CardZip.Open(path);
        Eq(CardZip.Origin.ThisServer, CardZip.Check(p, TestKey("ab:cd")), "checked");
        return p;
    }

    static void Refused(string path, string needle)
    {
        try { CardZip.Open(path); }
        catch (CardZipException e)
        {
            True(e.Message.IndexOf(needle, StringComparison.OrdinalIgnoreCase) >= 0, "message \"" + e.Message + "\" lacks \"" + needle + "\"");
            return;
        }
        Fail("accepted a zip it should refuse (" + needle + ")");
    }

    static void CardZipChecks()
    {
        Run("card zip: a dashboard zip opens, with what the card needs", delegate
        {
            string d = TempDir("zip-ok");
            CardPackage p = CardZip.Open(MakeZip(d, new ZipSpec()));
            Eq("pi02w", p.Board, "board");
            Eq("bcm2710-rpi-zero-2-w.dtb", p.BootMarker, "marker");
            True(p.IsPortal, "portal");
            Eq("Domovoi-Setup-3FA9", p.ApSsid, "ssid");
            SeqEq(new[] { "domovoi\\build-info.json", "domovoi\\device-info.json", "domovoi\\firstrun.sh", "domovoi\\payload.sha256", "domovoi\\payload.tar.gz", "domovoi\\server-identity.json", "userconf.txt" },
                p.Files.Select(f => f.Dest).OrderBy(x => x, StringComparer.Ordinal), "files to copy (no README, no config/cmdline)");
            True(p.Summary().Contains("Domovoi-Setup-3FA9"), "summary names the network");
        });
        Run("card zip: a USB card opens without a network", delegate
        {
            CardPackage p = CardZip.Open(MakeZip(TempDir("zip-usb"), new ZipSpec { Transport = "usb", Flags = "usb" }));
            True(!p.IsPortal && p.ApSsid == null, "usb");
        });
        Run("card zip: the newest card zip in a folder, a browser's (1) copy included", delegate
        {
            string d = TempDir("zip-newest");
            File.WriteAllText(Path.Combine(d, "domovoi-satellite-overlay.zip"), "old");
            File.SetLastWriteTimeUtc(Path.Combine(d, "domovoi-satellite-overlay.zip"), DateTime.UtcNow.AddHours(-2));
            File.WriteAllText(Path.Combine(d, "domovoi-satellite-overlay (1).zip"), "new");
            File.WriteAllText(Path.Combine(d, "other.zip"), "x");
            Eq(Path.Combine(d, "domovoi-satellite-overlay (1).zip"), CardZip.Newest(d), "newest");
            True(CardZip.Newest(Path.Combine(d, "missing")) == null, "no folder");
        });
        Run("card zip: refused when it isn't one, or is damaged", delegate
        {
            string d = TempDir("zip-bad");
            string notZip = Path.Combine(d, "x.zip");
            File.WriteAllText(notZip, "hello");
            Refused(notZip, "isn't a zip");
            Refused(Path.Combine(d, "missing.zip"), "no file");
            var s = new ZipSpec();
            s.Skip.Add("domovoi/build-info.json");
            Refused(MakeZip(d, s), "build-info.json");
            s = new ZipSpec();
            s.Skip.Add("domovoi/payload.sha256");
            Refused(MakeZip(d, s), "payload.sha256");
            CardPackage wrongSum = CardZip.Open(MakeZip(d, new ZipSpec { Sha = new string('0', 64) }));
            string told = null;
            try { CardZip.Check(wrongSum, TestKey("ab:cd")); }
            catch (CardZipException e) { told = e.Message; }
            True(told != null && told.Contains("damaged") && wrongSum.EntryHashes.Count == 0, "payload.sha256 names another payload: " + told);
            Refused(MakeZip(d, new ZipSpec { Schema = 2 }), "newer Domovoi");
            Refused(MakeZip(d, new ZipSpec { Board = "radxa-zero3w" }), "doesn't know");
            Refused(MakeZip(d, new ZipSpec { Ssid = "" }), "setup network");
            Refused(MakeZip(d, new ZipSpec { Transport = "carrier-pigeon" }), "setup route");
        });
        Run("card zip: names that could land outside the card's domovoi folder are refused", delegate
        {
            string d = TempDir("zip-names");
            foreach (string evil in new[] { "../boot.txt", "domovoi/../../x", "domovoi/sub/x.sh", "C:/Windows/x", "/etc/passwd", "domovoi/.hidden", "kernel8.img", "domovoi\\x" })
            {
                var s = new ZipSpec();
                s.Extra.Add(new KeyValuePair<string, byte[]>(evil, new byte[] { 1 }));
                Refused(MakeZip(d, s), "never does");
            }
            // ap.json or console.json in a zip are never copied: the helper writes its own ap.json.
            var t = new ZipSpec();
            t.Extra.Add(new KeyValuePair<string, byte[]>("domovoi/ap.json", Encoding.ASCII.GetBytes("{}")));
            True(CardZip.Open(MakeZip(d, t)).Files.All(f => f.Dest != "domovoi\\ap.json"), "ap.json from a zip is not copied");
        });
        Run("card zip: device names, FAT's case-blind names and trailing dots are refused", delegate
        {
            string d = TempDir("zip-fat");
            foreach (string evil in new[] { "domovoi/NUL", "domovoi/con.txt", "domovoi/COM1", "domovoi/lpt9.log", "domovoi/notes." })
            {
                var s1 = new ZipSpec();
                s1.Extra.Add(new KeyValuePair<string, byte[]>(evil, new byte[] { 1 }));
                Refused(MakeZip(d, s1), "never does");
            }
            foreach (string twin in new[] { "domovoi/PAYLOAD.TAR.GZ", "domovoi/FirstRun.sh", "Config.txt", "domovoi/firstrun.sh." })
            {
                var s2 = new ZipSpec();
                s2.Extra.Add(new KeyValuePair<string, byte[]>(twin, new byte[] { 1 }));
                Refused(MakeZip(d, s2), "twice");
            }
        });
        Run("card zip: only one this PC's Domovoi signed is accepted", delegate
        {
            CardPackage p = CardZip.Open(MakeZip(TempDir("zip-origin"), new ZipSpec()));
            Eq("ab:cd", p.ServerFingerprint, "the zip's server identity");
            Eq(CardZip.Origin.ThisServer, CardZip.Check(p, TestKey("ab:cd")), "signed here");
            Eq(CardZip.Origin.Unknown, CardZip.Check(p, null), "this PC's Domovoi not answering");
            CardPackage bare = CardZip.Open(MakeZip(TempDir("zip-unsigned"), new ZipSpec { Unsigned = true }));
            Eq(CardZip.Origin.Unsigned, CardZip.Check(bare, TestKey("ab:cd")), "no signature, the fingerprint copied");
            Eq(CardZip.Origin.OtherServer, CardZip.Check(bare, TestKey("ef:01")), "no signature, another server's");
            var spec = new ZipSpec { Unsigned = true };
            spec.Skip.Add("domovoi/server-identity.json");
            Eq(CardZip.Origin.Unsigned, CardZip.Check(CardZip.Open(MakeZip(TempDir("zip-anon"), spec)), TestKey("ab:cd")), "no signature and no identity");
        });
        Run("card signature: the server's own signature, checked by the helper's verifier", delegate
        {
            string d = TempDir("zip-signed");
            Dictionary<string, object> v = SignatureVector();
            ServerKey real = ServerKey.From(v);
            Func<List<KeyValuePair<string, byte[]>>> files = delegate
            {
                return Json.Obj(v, "files").Select(kv => new KeyValuePair<string, byte[]>(kv.Key, Convert.FromBase64String((string)kv.Value))).ToList();
            };
            Func<List<KeyValuePair<string, byte[]>>, CardZip.Origin> check = delegate (List<KeyValuePair<string, byte[]>> list)
            {
                string path = Path.Combine(d, "domovoi-satellite-overlay.zip");
                WriteZip(path, list, new HashSet<string>());
                return CardZip.Check(CardZip.Open(path), real);
            };
            Eq(CardZip.Origin.ThisServer, check(files()), "as the server wrote it");
            List<KeyValuePair<string, byte[]>> l = files();
            int hook = l.FindIndex(f => f.Key == "domovoi/firstrun.sh");
            l[hook] = new KeyValuePair<string, byte[]>("domovoi/firstrun.sh", Encoding.ASCII.GetBytes("#!/bin/sh\necho other\n"));
            Eq(CardZip.Origin.Altered, check(l), "another first-boot script");
            l = files();
            l.Add(new KeyValuePair<string, byte[]>("domovoi/extra.sh", new byte[] { 1 }));
            Eq(CardZip.Origin.Altered, check(l), "a file added");
            l = files();
            l.RemoveAll(f => f.Key == "userconf.txt");
            Eq(CardZip.Origin.Altered, check(l), "a file taken out");
            l = files();
            int m = l.FindIndex(f => f.Key == CardZip.ManifestJson);
            l[m] = new KeyValuePair<string, byte[]>(CardZip.ManifestJson, l[m].Value.Concat(new byte[] { 32 }).ToArray());
            Eq(CardZip.Origin.Altered, check(l), "the manifest changed");
            l = files();
            l.RemoveAll(f => f.Key == CardZip.ManifestSig);
            Eq(CardZip.Origin.Unsigned, check(l), "the signature taken out");
            byte[] other = Convert.FromBase64String(Json.Str(v, "public_key"));
            other[0] ^= 1;
            WriteZip(Path.Combine(d, "domovoi-satellite-overlay.zip"), files(), new HashSet<string>());
            ServerKey wrong = ServerKey.From(new Dictionary<string, object> { { "fingerprint", Json.Str(v, "fingerprint") }, { "public_key", Convert.ToBase64String(other) } });
            Eq(CardZip.Origin.Altered, CardZip.Check(CardZip.Open(Path.Combine(d, "domovoi-satellite-overlay.zip")), wrong), "another key");
            True(ServerKey.From(new Dictionary<string, object> { { "fingerprint", "x" } }) == null, "an identity without a key");
        });
        Run("card signature: a zip swapped after the check never gets its files onto the card", delegate
        {
            string zipDir = TempDir("swap-zip");
            CardPackage p = CardZip.Open(MakeZip(zipDir, new ZipSpec { Transport = "usb", Flags = "usb" }));
            Eq(CardZip.Origin.ThisServer, CardZip.Check(p, TestKey("ab:cd")), "checked");
            var swapped = new ZipSpec { Transport = "usb", Flags = "usb" };
            string path = MakeZip(zipDir, swapped);
            // Same size, other bytes.
            using (ZipArchive zip = ZipFile.Open(path, ZipArchiveMode.Update))
            {
                zip.GetEntry("domovoi/firstrun.sh").Delete();
                byte[] evil = Encoding.ASCII.GetBytes("#!/bin/sh\necho stage X\n");
                using (Stream w = zip.CreateEntry("domovoi/firstrun.sh").Open()) w.Write(evil, 0, evil.Length);
            }
            string card = FlashedCard("swap-card", "dtparam=audio=on\n", "console=tty1 rootwait\n");
            string said = null;
            try { CardWriter.Write(p, card, null, null); }
            catch (CardWriteException e) { said = e.Message; }
            True(said != null && said.Contains("changed"), "refused: " + said);
            True(!File.Exists(Path.Combine(card, "domovoi", "firstrun.sh")), "the other script isn't left on the card");
            True(!File.ReadAllText(Path.Combine(card, "cmdline.txt")).Contains("firstrun"), "no boot hook");
        });
        Run("card zip: the setup password's rules (overlay.py's alphabet and length)", delegate
        {
            True(SetupPassword.Problem("k7tqmzr4wd") == null, "a good one");
            True(SetupPassword.Problem(" K7TQ MZR4WD ") == null, "spaces and capitals are forgiven");
            Eq("k7tqmzr4wd", SetupPassword.Normalize(" K7TQ MZR4WD "), "normalized");
            True(SetupPassword.Problem("k7tqmzr4w").Contains("9 characters"), "too short");
            True(SetupPassword.Problem("k7tqmzr4wdd").Contains("11 characters"), "too long");
            True(SetupPassword.Problem("k7tqmzr4w0").Contains("never use 0, 1, l or o"), "a 0");
            True(SetupPassword.Problem("k7tqmzr4w!").Contains("isn't in these passwords"), "punctuation");
            True(SetupPassword.Problem("") != null, "empty");
        });
    }

    // -- the drive list ---------------------------------------------------

    sealed class FakeDrives : IDriveSource
    {
        public List<DriveFacts> Drives = new List<DriveFacts>();
        public Dictionary<string, string> Files = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        public List<DriveFacts> List() { return Drives; }
        public bool FileExists(string p) { return Files.ContainsKey(p); }
        public string ReadAllText(string p) { string v; if (!Files.TryGetValue(p, out v)) throw new FileNotFoundException(p); return v; }
        // The fake WMI layer: the disk behind each drive, null when it won't
        // say, an exception when it breaks (no entry).
        public Dictionary<string, long?> Disks = new Dictionary<string, long?>(StringComparer.OrdinalIgnoreCase);
        public List<string> DiskAsked = new List<string>();
        public long? DiskBytes(DriveFacts d)
        {
            DiskAsked.Add(d.Root);
            long? v;
            if (!Disks.TryGetValue(d.Root, out v)) throw new InvalidOperationException("WMI broke");
            return v;
        }

        public void Boot(string root, bool prepared, bool dtb)
        {
            Files[Path.Combine(root, "config.txt")] = prepared ? "dtparam=audio=on\n" + BootText.Marker + "\n" : "dtparam=audio=on\n";
            Files[Path.Combine(root, "cmdline.txt")] = "console=tty1 rootwait\n";
            if (dtb) Files[Path.Combine(root, "bcm2710-rpi-zero-2-w.dtb")] = "";
        }
    }

    static DriveFacts D(string root, bool removable, string format, bool ready)
    {
        return new DriveFacts { Root = root, Label = "bootfs", Format = format, Removable = removable, Ready = ready, Total = 512L << 20, Free = 400L << 20 };
    }

    static void CardDriveFilter()
    {
        Run("card drives: only removable FAT drives that look like a flashed Pi card", delegate
        {
            var f = new FakeDrives();
            f.Drives.Add(D(@"C:\", false, "NTFS", true));       // the system drive
            f.Drives.Add(D(@"D:\", false, "FAT32", true));      // a fixed disk, even FAT with Pi files
            f.Drives.Add(D(@"E:\", true, "FAT32", true));       // the card
            f.Drives.Add(D(@"F:\", true, "NTFS", true));        // a USB stick
            f.Drives.Add(D(@"G:\", true, "FAT32", false));      // an empty card reader
            f.Drives.Add(D(@"H:\", true, "FAT32", true));       // a FAT stick without Pi files
            f.Drives.Add(D(@"I:\", true, "exFAT", true));       // exFAT: no Pi boots from it
            f.Drives.Add(D(@"J:\", true, "FAT32", true));       // a Pi card for another board (no dtb)
            f.Boot(@"D:\", false, true);
            f.Boot(@"E:\", false, true);
            f.Boot(@"F:\", false, true);
            f.Boot(@"I:\", false, true);
            f.Boot(@"J:\", false, false);
            int others;
            var list = CardDrives.Find(f, "bcm2710-rpi-zero-2-w.dtb", out others);
            SeqEq(new[] { @"E:\" }, list.Select(t => t.Drive.Root), "offered");
            Eq(5, others, "other removable drives counted, fixed ones not");
        });
        Run("card drives: a removable C: or the Windows drive is never offered", delegate
        {
            var f = new FakeDrives();
            string sys = Path.GetPathRoot(Environment.GetFolderPath(Environment.SpecialFolder.Windows));
            f.Drives.Add(D(sys, true, "FAT32", true));
            f.Drives.Add(D(@"C:\", true, "FAT32", true));
            f.Boot(sys, false, true);
            f.Boot(@"C:\", false, true);
            int others;
            Eq(0, CardDrives.Find(f, "bcm2710-rpi-zero-2-w.dtb", out others).Count, "none");
        });
        Run("card drives: the card's own size beside its boot partition's, from the WMI layer", delegate
        {
            var f = new FakeDrives();
            foreach (string r in new[] { @"E:\", @"F:\", @"G:\" }) { f.Drives.Add(D(r, true, "FAT32", true)); f.Boot(r, false, true); }
            f.Drives.Add(D(@"H:\", true, "NTFS", true));
            f.Boot(@"H:\", false, true);
            f.Disks[@"E:\"] = 31914983424L;     // a "32 GB" card
            f.Disks[@"F:\"] = null;             // WMI doesn't say
            // G: has no entry: the fake WMI throws
            int others;
            var list = CardDrives.Find(f, "bcm2710-rpi-zero-2-w.dtb", out others);
            SeqEq(new[] { @"E:\", @"F:\", @"G:\" }, list.Select(t => t.Drive.Root), "all three still offered");
            Eq(31914983424L, list[0].Drive.CardBytes, "the card");
            Eq(0L, list[1].Drive.CardBytes, "unknown");
            Eq(0L, list[2].Drive.CardBytes, "a broken WMI is unknown, not a hidden card");
            True(!f.DiskAsked.Contains(@"H:\"), "only offered drives are looked up");
            Eq(512L << 20, list[0].Drive.Total, "the boot partition's size is still the volume's");
            Eq("32 GB", CardWizard.CardSize(31914983424L), "as the label says");
            Eq("8.0 GB", CardWizard.CardSize(7969177600L), "a small card");
            Eq("?", CardWizard.CardSize(0), "unknown");
            True(Wmi.DiskBytes(@"\\server\share") == null, "not a drive letter: no query");
        });
        Run("card drives: an already prepared card is marked", delegate
        {
            var f = new FakeDrives();
            f.Drives.Add(D(@"E:\", true, "FAT32", true));
            f.Drives.Add(D(@"K:\", true, "FAT", true));
            f.Boot(@"E:\", true, true);
            f.Boot(@"K:\", false, true);
            int others;
            var list = CardDrives.Find(f, "bcm2710-rpi-zero-2-w.dtb", out others);
            True(list[0].Prepared && !list[1].Prepared, "prepared flag");
            True(list[0].Title().StartsWith("E:  bootfs", StringComparison.Ordinal), list[0].Title());
        });
    }

    // -- writing a card ---------------------------------------------------

    static string FlashedCard(string name, string config, string cmdline)
    {
        string root = TempDir(name);
        File.WriteAllText(Path.Combine(root, "config.txt"), config, new UTF8Encoding(false));
        File.WriteAllText(Path.Combine(root, "cmdline.txt"), cmdline, new UTF8Encoding(false));
        File.WriteAllBytes(Path.Combine(root, "bcm2710-rpi-zero-2-w.dtb"), new byte[] { 0xd0, 0x0d, 0xfe, 0xed });
        File.WriteAllBytes(Path.Combine(root, "kernel8.img"), new byte[] { 1, 2, 3 });
        return root;
    }

    static string GoldenInput(string name, string which)
    {
        foreach (var i in Json.ObjList(Goldens(), "inputs"))
            if (Json.Str(i, "name") == name) return Utf(B64(i[which]));
        throw new InvalidOperationException("no golden input " + name);
    }

    static Dictionary<string, object> GoldenCase(string name, string flags)
    {
        foreach (var c in Json.ObjList(Goldens(), "cases"))
            if (Json.Str(c, "name") == name && Json.Str(c, "flags") == flags) return c;
        throw new InvalidOperationException("no golden case " + name);
    }

    static void CardWrites()
    {
        Run("card write: a stock bookworm card gets the server's files and edits, checked", delegate
        {
            string zipDir = TempDir("write-zip");
            var spec = new ZipSpec();
            CardPackage p = Checked(MakeZip(zipDir, spec));
            string card = FlashedCard("write-card", GoldenInput("bookworm stock", "config"), GoldenInput("bookworm stock", "cmdline"));
            var progress = new List<int>();
            CardWriteResult r = CardWriter.Write(p, card, "k7tqmzr4wd", (m, pct) => progress.Add(pct));
            var c = GoldenCase("bookworm stock", "portal");
            Eq(Json.Str(c, "config_sha256"), CardZip.Sha256Hex(File.ReadAllBytes(Path.Combine(card, "config.txt"))), "config.txt as the server writes it");
            Eq(Json.Str(c, "cmdline_sha256"), CardZip.Sha256Hex(File.ReadAllBytes(Path.Combine(card, "cmdline.txt"))), "cmdline.txt as the server writes it");
            True(File.ReadAllBytes(Path.Combine(card, "domovoi", "payload.tar.gz")).SequenceEqual(spec.Payload), "payload copied");
            True(File.ReadAllBytes(Path.Combine(card, "domovoi", "ap.json")).SequenceEqual(ApJson.Bytes("Domovoi-Setup-3FA9", "k7tqmzr4wd")), "ap.json");
            True(File.Exists(Path.Combine(card, "userconf.txt")), "userconf.txt at the root");
            True(!File.Exists(Path.Combine(card, "README.txt")), "no README on the card");
            True(File.ReadAllBytes(Path.Combine(card, "kernel8.img")).SequenceEqual(new byte[] { 1, 2, 3 }), "the card's own files untouched");
            True(r.Checked.Contains("domovoi/payload.tar.gz against payload.sha256") && r.Checked.Contains("cmdline.txt"), "checked");
            Eq("cmdline.txt", r.Written[r.Written.Count - 1], "the boot hook is written last");
            Eq(100, progress[progress.Count - 1], "progress ends at 100");
        });
        Run("card write: writing the same card again changes nothing but the copies", delegate
        {
            CardPackage p = Checked(MakeZip(TempDir("again-zip"), new ZipSpec()));
            string card = FlashedCard("again-card", GoldenInput("trixie CRLF", "config"), GoldenInput("trixie CRLF", "cmdline"));
            CardWriter.Write(p, card, "k7tqmzr4wd", null);
            byte[] cfg = File.ReadAllBytes(Path.Combine(card, "config.txt")), cmd = File.ReadAllBytes(Path.Combine(card, "cmdline.txt"));
            var c = GoldenCase("trixie CRLF", "portal");
            Eq(Json.Str(c, "config_sha256"), CardZip.Sha256Hex(cfg), "first write: the server's bytes");
            CardWriteResult r = CardWriter.Write(p, card, "k7tqmzr4wd", null);
            True(!r.ConfigChanged && !r.CmdlineChanged, "no second edit");
            True(File.ReadAllBytes(Path.Combine(card, "config.txt")).SequenceEqual(cfg) && File.ReadAllBytes(Path.Combine(card, "cmdline.txt")).SequenceEqual(cmd), "same bytes");
        });
        Run("card write: a USB-mic Wi-Fi card and a USB card", delegate
        {
            CardPackage p = Checked(MakeZip(TempDir("mic-zip"), new ZipSpec { Flags = "portal-usb-mic" }));
            string card = FlashedCard("mic-card", GoldenInput("an existing dwc_otg.speed", "config"), GoldenInput("an existing dwc_otg.speed", "cmdline"));
            CardWriter.Write(p, card, "k7tqmzr4wd", null);
            Eq(Json.Str(GoldenCase("an existing dwc_otg.speed", "portal-usb-mic"), "cmdline_sha256"), CardZip.Sha256Hex(File.ReadAllBytes(Path.Combine(card, "cmdline.txt"))), "dwc_otg.speed kept as it was");
            CardPackage u = Checked(MakeZip(TempDir("usb-zip"), new ZipSpec { Transport = "usb", Flags = "usb" }));
            string ucard = FlashedCard("usb-card", GoldenInput("bookworm stock", "config"), GoldenInput("bookworm stock", "cmdline"));
            CardWriter.Write(u, ucard, null, null);
            True(!File.Exists(Path.Combine(ucard, "domovoi", "ap.json")), "a USB card has no ap.json");
            Eq(Json.Str(GoldenCase("bookworm stock", "usb"), "config_sha256"), CardZip.Sha256Hex(File.ReadAllBytes(Path.Combine(ucard, "config.txt"))), "usb config");
        });
        Run("card write: refused before anything is written", delegate
        {
            CardPackage p = Checked(MakeZip(TempDir("refuse-zip"), new ZipSpec()));
            string card = FlashedCard("refuse-card", "x=1\n", "rootwait\n");
            Throws<CardWriteException>(() => CardWriter.Write(p, card, "k7tqmzr4w0", null), "a wrong password");
            Eq(0, Directory.GetFileSystemEntries(card).Count(e => e.EndsWith("domovoi", StringComparison.Ordinal)), "no domovoi folder after a refusal");
            File.Delete(Path.Combine(card, "bcm2710-rpi-zero-2-w.dtb"));
            Throws<CardWriteException>(() => CardWriter.Write(p, card, "k7tqmzr4wd", null), "not a Pi card any more");
            Eq("x=1\n", File.ReadAllText(Path.Combine(card, "config.txt")), "config untouched");
            Throws<CardWriteException>(() => CardWriter.CheckFree(10L << 20, 300L << 20), "too little room");
            CardWriter.CheckFree(300L << 20, 300L << 20);
        });
        Run("card write: a card already running another first-boot script is caught", delegate
        {
            var tokens = BootText.TokensFromZip(Utf(B64(((Dictionary<string, object>)Json.Obj(Goldens(), "zips")["portal"])["cmdline"])));
            True(CardChecks.CmdlineProblem(GoldenInput("another first-boot script (Imager)", "cmdline"), tokens) != null, "Imager's systemd.run");
            True(CardChecks.CmdlineProblem(GoldenInput("bookworm stock", "cmdline"), tokens) == null, "stock");
            True(CardChecks.CmdlineProblem(GoldenInput("the first-boot hook already there", "cmdline"), tokens) == null, "ours");
        });
        Run("card write: eject takes only a drive letter", delegate
        {
            Eq(@"\\.\E:", Eject.VolumePath(@"e:\"), "E:");
            Eq(@"\\.\E:", Eject.VolumePath("E:"), "E: without a slash");
            Throws<ArgumentException>(() => Eject.VolumePath(@"C:\Users\x"), "a path");
            Throws<ArgumentException>(() => Eject.VolumePath(@"\\server\share"), "a share");
        });
    }

    // -- status -----------------------------------------------------------

    static void TrayStatus()
    {
        DateTime now = new DateTime(2026, 10, 17, 12, 0, 0, DateTimeKind.Utc);
        TimeSpan grace = TimeSpan.FromMinutes(10);
        Func<Facts, DateTime, Verdict> decide = (f, since) => Status.Decide(f, since, now, grace);
        Run("status: what the icon says", delegate
        {
            Eq(TrayState.Running, decide(new Facts { Service = ServiceFact.Running, Web = WebFact.Ok }, now).State, "healthy");
            Eq(TrayState.Running, decide(new Facts { Service = ServiceFact.NotInstalled, Web = WebFact.Ok }, now).State, "answering without the service (a hand install)");
            Eq(TrayState.Stopped, decide(new Facts { Service = ServiceFact.Stopped }, now).State, "stopped");
            Eq("Domovoi is stopped", decide(new Facts { Service = ServiceFact.Stopped }, now).Line, "stopped words");
            Eq(TrayState.Starting, decide(new Facts { Service = ServiceFact.Starting }, now.AddHours(-3)).State, "the service starting");
            Eq(TrayState.Starting, decide(new Facts { Service = ServiceFact.Stopping }, now).State, "stopping");
            Eq(TrayState.Starting, decide(new Facts { Service = ServiceFact.Running }, now.AddMinutes(-9)).State, "inside the grace");
            Verdict late = decide(new Facts { Service = ServiceFact.Running }, now.AddMinutes(-11));
            Eq(TrayState.Problem, late.State, "past the grace");
            Eq("Nothing is answering.", late.Detail, "nothing");
            Eq("The voice service isn't running.", decide(new Facts { Service = ServiceFact.Running, Web = WebFact.Degraded, DbReachable = true, CoreAlive = false }, now.AddHours(-1)).Detail, "core down");
            Eq("Its database isn't answering.", decide(new Facts { Service = ServiceFact.Running, Web = WebFact.Degraded, DbReachable = false, CoreAlive = true }, now.AddHours(-1)).Detail, "db down");
            Eq("The dashboard isn't answering.", decide(new Facts { Service = ServiceFact.Running, CoreAlive = true }, now.AddHours(-1)).Detail, "web down");
            Eq("Domovoi isn't installed on this PC", decide(new Facts { Service = ServiceFact.NotInstalled }, now).Line, "not installed");
            foreach (ServiceFact sf in Enum.GetValues(typeof(ServiceFact)))
                foreach (WebFact wf in Enum.GetValues(typeof(WebFact)))
                {
                    Verdict v = decide(new Facts { Service = sf, Web = wf }, now.AddHours(-1));
                    True(v.Line.Length > 0 && v.Line.Length <= 63, "tooltip fits: " + v.Line);
                }
        });
        Run("status: a Setup that didn't finish shows in the menu, running or not (2026-11-16)", delegate
        {
            SetupOutcome bad = SetupOutcome.Failure("1.2.1", "checkout", "provision-manifest.conf line 54: unknown key docker_debian_key_url", 13, now);
            Verdict v = decide(new Facts { Service = ServiceFact.Running, Web = WebFact.Ok, Setup = bad }, now);
            Eq(TrayState.Running, v.State, "Domovoi still runs");
            Eq("Domovoi is running", v.Line, "and says so");
            Eq("Domovoi Setup 1.2.1 didn't finish. Run the newest Setup again.", v.Detail, "the menu's second line");
            Verdict down = decide(new Facts { Service = ServiceFact.Running, Setup = bad }, now.AddHours(-1));
            Eq(TrayState.Problem, down.State, "down");
            Eq(bad.MenuLine(), down.Detail, "the Setup is the likelier why");
            Eq(null, decide(new Facts { Service = ServiceFact.Running, Web = WebFact.Ok, Setup = SetupOutcome.Ok("1.3.0", 14, now) }, now).Detail, "a finished Setup: nothing");
            string dir = TempDir("setup-json");
            string path = System.IO.Path.Combine(dir, SetupOutcome.TrayFile);
            True(Probe.ReadSetup(path) == null, "no file");
            System.IO.File.WriteAllText(path, Json.Serialize(bad.ToJson()));
            SetupOutcome back = Probe.ReadSetup(path);
            True(back != null && back.Failed && back.NoticeId() == bad.NoticeId(), "the host's file reads back");
            System.IO.File.WriteAllText(path, "{not json");
            True(Probe.ReadSetup(path) == null, "garbage");
        });
        Run("status: WSL went away (an update of WSL): the icon says so and waits", delegate
        {
            var updating = new WslFacts { MsiBusy = true, Version = "2.7.14.0", Service = WslService.Stopped };
            Verdict v = decide(new Facts { Service = ServiceFact.Running, Wsl = updating, WslVersionWhenUp = "2.7.14.0" }, now.AddHours(-1));
            Eq(TrayState.Starting, v.State, "waiting, never 'a problem', however long the install");
            Eq("Domovoi stopped: Windows updated WSL, starting again\u2026", v.Line, "the words");
            True(v.Line.Length <= 63, "fits a tooltip");
            // A host the admin stopped, even while WSL updates: plainly
            // stopped (no dependency now, so the update never stops it).
            Eq("Domovoi is stopped", decide(new Facts { Service = ServiceFact.Stopped, Wsl = updating, WslVersionWhenUp = "2.7.14.0" }, now).Line, "stopped on purpose during an update");
            Eq(TrayState.Starting, decide(new Facts { Service = ServiceFact.Stopping, Wsl = updating }, now).State, "stopping: the usual words");
            True(decide(new Facts { Service = ServiceFact.Stopping, Wsl = updating }, now).Line != WslOutage.UpdatedMessage, "not the WSL words");
            // A new wsl.exe, back up: still coming back, for twice the grace.
            var back = new WslFacts { Version = "3.0.5.0", Service = WslService.Running };
            Eq(WslOutage.UpdatedMessage, decide(new Facts { Service = ServiceFact.Running, Wsl = back, WslVersionWhenUp = "2.7.14.0" }, now.AddMinutes(-15)).Line, "coming back");
            Eq(TrayState.Problem, decide(new Facts { Service = ServiceFact.Running, Wsl = back, WslVersionWhenUp = "2.7.14.0" }, now.AddMinutes(-25)).State, "past twice the grace: a problem again");
            // WSLService stopped without an update.
            var stopped = new WslFacts { Version = "2.7.14.0", Service = WslService.Stopped };
            Eq(WslOutage.StoppedMessage, decide(new Facts { Service = ServiceFact.Running, Wsl = stopped, WslVersionWhenUp = "2.7.14.0" }, now.AddHours(-1)).Line, "WSL stopped");
            // A host someone stopped, WSL not updated: plainly stopped.
            Eq("Domovoi is stopped", decide(new Facts { Service = ServiceFact.Stopped, Wsl = stopped, WslVersionWhenUp = "2.7.14.0" }, now).Line, "stopped by hand");
            // WSL fine: the usual words.
            var fine = new WslFacts { Version = "2.7.14.0", Service = WslService.Running };
            Eq(TrayState.Problem, decide(new Facts { Service = ServiceFact.Running, Wsl = fine, WslVersionWhenUp = "2.7.14.0" }, now.AddHours(-1)).State, "WSL fine: a problem past the grace");
            Eq(TrayState.Running, decide(new Facts { Service = ServiceFact.Running, Web = WebFact.Ok, Wsl = updating }, now).State, "answering wins");
        });
        Run("status: the grace counts from the first poll that saw it up but not ready", delegate
        {
            var clock = new ReadyClock();
            Eq(now, clock.Since(new Facts { Service = ServiceFact.Stopped }, now), "stopped: no clock");
            Eq(now.AddMinutes(1), clock.Since(new Facts { Service = ServiceFact.Running }, now.AddMinutes(1)), "starts");
            Eq(now.AddMinutes(1), clock.Since(new Facts { Service = ServiceFact.Running }, now.AddMinutes(5)), "keeps its start");
            clock.Since(new Facts { Service = ServiceFact.Running, Web = WebFact.Ok }, now.AddMinutes(6));
            Eq(now.AddMinutes(7), clock.Since(new Facts { Service = ServiceFact.Running }, now.AddMinutes(7)), "restarts after a healthy poll");
        });
        Run("status: notifications only when Domovoi goes down or comes back", delegate
        {
            var n = new Notifier();
            Func<TrayState, string[]> next = s => n.Next(new Verdict { State = s, Line = s == TrayState.Stopped ? "Domovoi is stopped" : "x", Detail = "d" });
            True(next(TrayState.Running) == null, "not at start");
            True(next(TrayState.Running) == null, "not every poll");
            True(next(TrayState.Starting) == null, "not while restarting");
            True(next(TrayState.Running) == null, "an update that came back: nothing");
            Eq("Domovoi is stopped", next(TrayState.Stopped)[0], "down");
            True(next(TrayState.Problem) == null, "still down");
            Eq("Domovoi is running again", next(TrayState.Running)[0], "back");
            var m = new Notifier();
            True(m.Next(new Verdict { State = TrayState.Problem, Line = "Domovoi has a problem" }) == null, "a tray that starts on a problem says nothing yet");
        });
    }

    // -- network addresses ------------------------------------------------

    static AdapterFacts A(string name, bool up, string gw, params string[] ips)
    {
        var a = new AdapterFacts { Name = name, Up = up };
        if (gw != null) a.Gateways.Add(gw);
        a.Addresses.AddRange(ips);
        return a;
    }

    static void TrayAddresses()
    {
        Run("addresses: the adapter with the default route, private addresses only", delegate
        {
            var list = Addresses.Pick(new[]
            {
                A("Ethernet", true, "192.168.1.1", "192.168.1.30"),
                A("vEthernet (Default Switch)", true, null, "172.20.16.1"),
                A("Tailscale", true, "0.0.0.0", "100.101.102.103"),
                A("Wi-Fi", false, "192.168.1.1", "192.168.1.31"),
                new AdapterFacts { Name = "Loopback", Up = true, LoopbackOrTunnel = true, Gateways = { "127.0.0.1" }, Addresses = { "127.0.0.1" } },
                A("VPN", true, "10.8.0.1", "203.0.113.5"),
            });
            SeqEq(new[] { "192.168.1.30 Ethernet" }, list.Select(x => x.Address + " " + x.Adapter), "one");
            var two = Addresses.Pick(new[] { A("Ethernet", true, "192.168.1.1", "192.168.1.30"), A("Wi-Fi", true, "192.168.1.1", "192.168.1.31", "192.168.1.30") });
            SeqEq(new[] { "192.168.1.30", "192.168.1.31" }, two.Select(x => x.Address), "two, each once");
            Eq("http://192.168.1.30:6369", Addresses.Url("http://localhost:6369", "192.168.1.30"), "url");
            Eq("http://192.168.1.30:6390", Addresses.Url("http://127.0.0.1:6390", "192.168.1.30"), "a developer's port");
        });
    }

    // -- sign-in registration ---------------------------------------------

    sealed class MemStore : ITrayStore
    {
        public string Machine, User;
        public Dictionary<string, int> Values = new Dictionary<string, int>();
        public string MachineRun() { return Machine; }
        public string UserRun() { return User; }
        public void SetUserRun(string c) { User = c; }
        public int? Dword(string n) { int v; return Values.TryGetValue(n, out v) ? (int?)v : null; }
        public void SetDword(string n, int v) { Values[n] = v; }
    }

    static void TrayStartup()
    {
        const string installed = @"C:\Program Files\Domovoi\DomovoiTray.exe";
        const string copy = @"C:\Users\alex\Downloads\DomovoiTray.exe";
        Func<string, bool> exists = p => p == installed || p == copy;
        Run("startup: a copy run on its own registers itself for this account's sign-in", delegate
        {
            var s = new MemStore();
            string to;
            Eq(LaunchAction.Continue, Startup.OnLaunch(s, copy, false, exists, out to), "continue");
            Eq("\"" + copy + "\" --autostart", s.User, "HKCU Run");
            Startup.SetStartWithWindows(s, copy, false, exists);
            True(s.User == null && s.Values[Startup.StartPref] == 0, "off removes it");
            Eq(LaunchAction.Quit, Startup.OnLaunch(s, copy, true, exists, out to), "the sign-in start of an account that said no");
            True(s.User == null, "and doesn't put it back");
            Eq(LaunchAction.Continue, Startup.OnLaunch(s, copy, false, exists, out to), "started by hand");
            True(s.User == null, "still off");
            Startup.SetStartWithWindows(s, copy, true, exists);
            Eq("\"" + copy + "\" --autostart", s.User, "on again");
        });
        Run("startup: Setup's machine-wide start wins; a per-account copy steps aside", delegate
        {
            var s = new MemStore { Machine = "\"" + installed + "\" --autostart", User = "\"" + copy + "\" --autostart" };
            string to;
            Eq(LaunchAction.HandOver, Startup.OnLaunch(s, copy, false, exists, out to), "hand over");
            Eq(installed, to, "to Setup's copy");
            True(s.User == null, "the per-account start removed");
            Eq(LaunchAction.Continue, Startup.OnLaunch(s, installed, true, exists, out to), "Setup's copy runs");
            Startup.SetStartWithWindows(s, installed, false, exists);
            True(s.User == null && s.Values[Startup.StartPref] == 0, "off is this account's setting; HKLM untouched");
            Eq(LaunchAction.Quit, Startup.OnLaunch(s, installed, true, exists, out to), "then its sign-in start does nothing");
            Eq(LaunchAction.Continue, Startup.OnLaunch(new MemStore { Machine = "\"" + @"C:\gone\DomovoiTray.exe" + "\" --autostart" }, copy, false, exists, out to), "a machine value whose exe is gone is ignored");
        });
        Run("startup: a copy run on its own registers a private copy, which Setup's later replaces", delegate
        {
            string dl = TempDir("dl"), local = Path.Combine(TempDir("local"), "Programs-Domovoi");
            string exe = Path.Combine(dl, "DomovoiTray.exe");
            File.WriteAllText(exe, "v1");
            string reg = LocalCopy.Ensure(exe, null, local);
            Eq(Path.Combine(local, "DomovoiTray.exe"), reg, "registers the private copy");
            Eq("v1", File.ReadAllText(reg), "copied");
            File.WriteAllText(exe, "v2");
            Eq("v2", File.ReadAllText(LocalCopy.Ensure(exe, null, local)), "a newer download refreshes it");
            Eq(reg, LocalCopy.Ensure(reg, null, local), "run from the private copy: itself");
            Eq(exe, LocalCopy.Ensure(exe, @"C:\Program Files\Domovoi\DomovoiTray.exe", local), "Setup's copy installed: nothing to register");
            True(!File.Exists(reg), "and the private copy goes");
        });
        Run("startup: Setup's copy started at sign-in after the uninstaller removed its value quits (2026-12-09 VM test)", delegate
        {
            const string folder = @"C:\Program Files\Domovoi";
            True(Startup.SetupCopyOrphaned(installed, null, true, folder), "no machine value, Setup's folder, sign-in start: quit");
            True(Startup.SetupCopyOrphaned(@"c:\program files\domovoi\DomovoiTray.exe", null, true, folder + "\\"), "any case, a trailing backslash");
            True(!Startup.SetupCopyOrphaned(installed, installed, true, folder), "the machine value is there: runs");
            True(!Startup.SetupCopyOrphaned(installed, null, false, folder), "started by hand: runs");
            True(!Startup.SetupCopyOrphaned(copy, null, true, folder), "a copy run on its own registers itself, as before");
            True(!Startup.SetupCopyOrphaned(@"C:\Program Files\Domovoi\sub\DomovoiTray.exe", null, true, folder), "not Setup's folder itself");
            True(!Startup.SetupCopyOrphaned(@"C:\Program Files\Domovoi2\DomovoiTray.exe", null, true, folder), "not a folder that only starts the same");
            True(!Startup.SetupCopyOrphaned(null, null, true, folder) && !Startup.SetupCopyOrphaned(installed, null, true, null), "nothing to compare");
            True(Startup.SetupFolder.EndsWith(@"\Domovoi", StringComparison.Ordinal), "Setup's folder");
        });
        Run("startup: the Run command's exe", delegate
        {
            Eq(installed, Startup.ExeOf("\"" + installed + "\" --autostart"), "quoted");
            Eq(@"C:\x\DomovoiTray.exe", Startup.ExeOf(@"C:\x\DomovoiTray.exe --autostart"), "bare");
            True(Startup.ExeOf(null) == null && Startup.ExeOf("") == null, "none");
            True(Startup.KeepAwake(new MemStore()) && Startup.StartWithWindows(new MemStore()), "both on by default");
        });
    }

    // -- the command line -------------------------------------------------

    static void TrayOptions()
    {
        Run("options: the real tray by default; any override is a developer run", delegate
        {
            Options o = Options.Parse(new string[0]);
            True(!o.Dev && o.WebUrl == "http://127.0.0.1:6369" && o.CoreUrl == "http://127.0.0.1:6370" && o.Service == "DomovoiHost", "defaults");
            o = Options.Parse(new[] { "--autostart" });
            True(o.Autostart && !o.Dev, "autostart");
            o = Options.Parse(new[] { "--web-url", "http://127.0.0.1:6390/", "--core-url", "http://127.0.0.1:6394", "--service", "DomovoiHostTest" });
            True(o.Dev && o.Profile == "dev", "developer profile implied");
            Eq("http://127.0.0.1:6390", o.WebUrl, "web url tidied");
            Eq("DomovoiHostTest", o.Service, "a fake service");
            True(Options.Parse(new[] { "--service", "-" }).Service == null, "no service");
            Eq(30.0, Options.Parse(new[] { "--grace", "30" }).Grace.TotalSeconds, "grace");
            Throws<ArgumentException>(() => Options.Parse(new[] { "--web-url", "file:///c:/x" }), "not http");
            Throws<ArgumentException>(() => Options.Parse(new[] { "--web-url", "http://u:p@localhost:6369" }), "a password in the URL");
            Throws<ArgumentException>(() => Options.Parse(new[] { "--service", "Domovoi Host'; x" }), "a service name with quotes");
            Throws<ArgumentException>(() => Options.Parse(new[] { "--profile", "../x" }), "a profile path");
            Throws<ArgumentException>(() => Options.Parse(new[] { "--bogus" }), "unknown");
            Eq("http://127.0.0.1:6369/#manual", TrayApp.ManualUrl(Options.Parse(new string[0]).WebUrl), "the user manual");
            Eq("http://127.0.0.1:6369", Probe.Loopback("http://localhost:6369"), "probes go to IPv4 loopback");
            Eq("http://127.0.0.1:6390", Probe.Loopback("http://127.0.0.1:6390"), "an address stays");
            Eq("http://192.168.1.30:6369", Probe.Loopback("http://192.168.1.30:6369"), "a LAN address stays");
            Eq("http://127.0.0.1:6390/#manual", TrayApp.ManualUrl(Options.Parse(new[] { "--web-url", "http://127.0.0.1:6390" }).WebUrl), "the manual follows --web-url");
        });
        Run("admin: restart and copy-logs commands", delegate
        {
            Eq("-NoProfile -NonInteractive -WindowStyle Hidden -Command \"$env:PSModulePath = [Environment]::GetEnvironmentVariable('PSModulePath', 'Machine'); "
                + @"Microsoft.PowerShell.Management\Restart-Service -Name 'DomovoiHost'" + "\"", Admin.RestartArguments("DomovoiHost"), "restart, from the machine's modules only");
            True(Admin.InsideProfile(@"C:\Users\alex\Documents", @"C:\Users\alex"), "Documents in the profile");
            True(Admin.InsideProfile(@"C:\Users\alex\OneDrive\Documents", @"C:\Users\alex\"), "OneDrive's Documents");
            True(!Admin.InsideProfile(@"C:\Windows\System32", @"C:\Users\alex"), "a Documents pointed at Windows");
            True(!Admin.InsideProfile(@"C:\Users\alexander\Documents", @"C:\Users\alex"), "another profile with the same start");
            Throws<ArgumentException>(() => Admin.RestartArguments("x'; Stop-Computer; '"), "no injection");
            Throws<ArgumentException>(() => Admin.RestartArguments(null), "no service");
            True(Admin.PowerShell.StartsWith(Environment.SystemDirectory, StringComparison.OrdinalIgnoreCase), "System32's PowerShell");
            Eq("copy-logs --kind install --dest \"C:\\Users\\alex\\Documents\\Domovoi logs\"", Admin.CopyLogsArguments(@"C:\Users\alex\Documents\Domovoi logs\"), "copy logs");
        });
    }

    // -- the phone code ---------------------------------------------------

    static void TrayQr()
    {
        Run("qr: versions, finder patterns, timing and format bits", delegate
        {
            QrCode q = QrCode.EncodeText("http://192.168.1.30:6369", QrEcc.Medium, -1, true);
            Eq(2, q.Version, "a dashboard address fits version 2");
            Eq(25, q.Size, "size");
            foreach (int[] corner in new[] { new[] { 0, 0 }, new[] { q.Size - 7, 0 }, new[] { 0, q.Size - 7 } })
                for (int dy = 0; dy < 7; dy++)
                    for (int dx = 0; dx < 7; dx++)
                    {
                        int d = Math.Max(Math.Abs(dx - 3), Math.Abs(dy - 3));
                        Eq(d != 2, q.Dark(corner[0] + dx, corner[1] + dy), "finder module");
                    }
            for (int i = 8; i < q.Size - 8; i++) Eq(i % 2 == 0, q.Dark(i, 6), "timing row");
            True(q.Dark(8, q.Size - 8), "the dark module");
            // The format bits read back (both copies) as this code's ECC and mask.
            int bits = 0;
            for (int i = 0; i <= 5; i++) if (q.Dark(8, i)) bits |= 1 << i;
            if (q.Dark(8, 7)) bits |= 1 << 6;
            if (q.Dark(8, 8)) bits |= 1 << 7;
            if (q.Dark(7, 8)) bits |= 1 << 8;
            for (int i = 9; i < 15; i++) if (q.Dark(14 - i, 8)) bits |= 1 << i;
            int bits2 = 0;
            for (int i = 0; i < 8; i++) if (q.Dark(q.Size - 1 - i, 8)) bits2 |= 1 << i;
            for (int i = 8; i < 15; i++) if (q.Dark(8, q.Size - 15 + i)) bits2 |= 1 << i;
            Eq(bits, bits2, "two copies agree");
            int data = (bits ^ 0x5412) >> 10;
            int[] eccBits = { 1, 0, 3, 2 };
            Eq(eccBits[(int)q.Ecc], data >> 3, "ecc in the format bits");
            Eq(q.Mask, data & 7, "mask in the format bits");
            True(QrCode.EncodeText(new string('a', 300), QrEcc.Low, -1, false).Version >= 9, "long text encodes");
            True(QrCode.EncodeText(new string('a', 400), QrEcc.Medium, -1, true).Version >= 10, "16-bit count from version 10");
        });
        Run("qr: matches the reference encoder module for module", delegate
        {
            foreach (string[] r in QrReference.Cases)
            {
                QrCode q = QrCode.EncodeText(r[0], (QrEcc)int.Parse(r[1]), int.Parse(r[2]), false);
                Eq(r[3], q.Text(), "\"" + r[0] + "\" ecc " + r[1] + " mask " + r[2]);
            }
            True(QrReference.Cases.Length >= 3, "cases");
        });
        Run("setup-code qr: the code in the fragment only, on a LAN address only", delegate
        {
            const string code = "amber-anchor-aspen-aster-bank-barn-bay-bell";
            string url = Domovoi.Windows.Helper.SetupQr.ClaimUrl("192.168.1.30", code);
            Eq("http://192.168.1.30:6369/#setup-code=" + code, url, "the payload");
            var u = new Uri(url);
            True(u.AbsolutePath == "/" && u.Query == "", "nothing in the path or the query");
            Eq("#setup-code=" + code, u.Fragment, "the fragment");
            Eq(null, Domovoi.Windows.Helper.SetupQr.ClaimUrl("127.0.0.1", code), "not loopback");
            Eq(null, Domovoi.Windows.Helper.SetupQr.ClaimUrl("0.0.0.0", code), "not any");
            Eq(null, Domovoi.Windows.Helper.SetupQr.ClaimUrl("fe80::1", code), "IPv4 only");
            Eq(null, Domovoi.Windows.Helper.SetupQr.ClaimUrl("", code), "no address");
            Eq(null, Domovoi.Windows.Helper.SetupQr.ClaimUrl("auto", code), "not a word");
            Eq(null, Domovoi.Windows.Helper.SetupQr.ClaimUrl("192.168.1.30", "amber-anchor#x"), "not a code");
            QrCode q = Domovoi.Windows.Helper.SetupQr.Encode(url);
            string bits = Domovoi.Windows.Helper.SetupQr.Bits(q);
            Eq(q.Size * q.Size, bits.Length, "one character a module");
            Eq(q.Text().Replace("\n", "").Replace('#', '1').Replace('.', '0'), bits, "row by row, 1 dark");
            True(q.Size <= 45, "small enough for Setup's page");
        });
    }

    // -- the rest ----------------------------------------------------------

    static void TrayMisc()
    {
        Run("awake: the line about sleeping when nobody is signed in", delegate
        {
            Eq("Windows won't put this PC to sleep by itself.", Awake.SignedOutLine(0, 0), "never");
            Eq("When nobody is signed in, Windows still sleeps it after 30 minutes.", Awake.SignedOutLine(1800, 0), "30 min");
            Eq("When nobody is signed in, Windows still sleeps it after 3 hours.", Awake.SignedOutLine(0, 10800), "hibernate only");
            Eq("When nobody is signed in, Windows still sleeps it after 1 minute.", Awake.SignedOutLine(60, 7200), "the first of the two");
            True(Awake.SignedOutLine(null, null) == null, "unknown: no line");
        });
        Run("icons: every state draws at every size", delegate
        {
            foreach (TrayState s in Enum.GetValues(typeof(TrayState)))
                foreach (int size in new[] { 16, 20, 24, 32 })
                    using (var b = Icons.Picture(s, size)) Eq(size, b.Width, s + " " + size);
            True(Icons.DotColor(TrayState.Running) != Icons.DotColor(TrayState.Problem), "colours differ");
        });
    }

    // -- the setup network's password, fetched (CardKeys) -------------------

    // Answers for the server, and counts what it was asked.
    sealed class FakeKeys : ICardKeys
    {
        public KeyAnswer ClaimAnswer = KeyAnswer.Got("k7tqmzr4wd", false);
        public KeyAnswer AdminAnswer = KeyAnswer.Got("m3n4p5q6r7", true);
        public int Claims, AdminFetches;
        public string LastAdminPassword, LastSsid;
        public long LastJob;

        public KeyAnswer Claim(CardClaim c) { Claims++; LastJob = c.JobId; return ClaimAnswer; }

        public KeyAnswer AdminFetch(long jobId, string ssid, string password)
        {
            AdminFetches++; LastJob = jobId; LastSsid = ssid; LastAdminPassword = password;
            return AdminAnswer;
        }
    }

    const string GoodSecret = "Zm9vYmFyYmF6cXV4cXV1eHF1dXhxdXV4cXV1eHF1dXg";

    static KeyValuePair<string, byte[]> ClaimEntry(long job, string expiresAt)
    {
        return new KeyValuePair<string, byte[]>("domovoi/claim.json", Encoding.UTF8.GetBytes(
            "{\n  \"schema\": 1,\n  \"job_id\": " + Inv.S(job) + ",\n  \"secret\": \"" + GoodSecret + "\",\n  \"expires_at\": \"" + expiresAt + "\"\n}"));
    }

    static string Tomorrow() { return DateTime.UtcNow.AddHours(20).ToString("yyyy-MM-ddTHH:mm:ssZ", System.Globalization.CultureInfo.InvariantCulture); }

    // A wizard on a Wi-Fi setup card's files, the card chosen, Next not yet clicked.
    static CardWizard WizardAtCard(ZipSpec spec, ICardKeys keys, Func<System.Windows.Forms.IWin32Window, string> ask)
    {
        string zip = MakeZip(TempDir("key-zip"), spec);
        var f = new FakeDrives();
        f.Drives.Add(D(@"E:\", true, "FAT32", true));
        f.Boot(@"E:\", false, true);
        f.Disks[@"E:\"] = 32000000000L;
        var w = new CardWizard("http://127.0.0.1:1", f, TempDir("key-downloads"), delegate { }, delegate { return TestKey("ab:cd"); }, keys, ask);
        IntPtr h = w.Handle;   // the list's selection needs its window
        w.SetZip(zip);
        w.WaitForCheck();
        True(w.Key == null, "nothing fetched before the card");
        w.GoTo(CardStep.Card);
        Eq(1, w.CardCount, "the fake card is offered");
        w.SelectCard(0);
        return w;
    }

    // A card zip with one of its own bytes changed: at(the file's bytes).
    static string Patched(string dir, Action<byte[]> at)
    {
        string path = MakeZip(dir, new ZipSpec());
        byte[] b = File.ReadAllBytes(path);
        at(b);
        File.WriteAllBytes(path, b);
        return path;
    }

    // Where the last "PK\x05\x06" (the end of a zip's directory) starts.
    static int EndRecord(byte[] b)
    {
        int at = b.Length - 22;
        while (at >= 0 && !(b[at] == 0x50 && b[at + 1] == 0x4b && b[at + 2] == 5 && b[at + 3] == 6)) at--;
        return at;
    }

    static void CardZipLimits()
    {
        Run("card zip limits: size on disk, count of names and size of the directory, before .NET reads them", delegate
        {
            string d = TempDir("zip-huge");
            string big = Path.Combine(d, "domovoi-satellite-overlay.zip");
            using (var f = new FileStream(big, FileMode.Create)) f.SetLength(CardZip.FileMax + 1);
            Refused(big, "far too big");
            File.Delete(big);
            var many = new ZipSpec();
            for (int i = 0; i <= CardZip.EntryMax; i++) many.Extra.Add(new KeyValuePair<string, byte[]>("domovoi/f" + Inv.S(i), new byte[] { 1 }));
            Refused(MakeZip(d, many), "far too big");
            // A list of names said to be 128 KB, then one that is not where
            // the record says.
            Refused(Patched(d, b => { int e = EndRecord(b); b[e + 12] = 0; b[e + 13] = 0; b[e + 14] = 2; }), "far too big");
            Refused(Patched(d, b => b[EndRecord(b) + 16] ^= 1), "isn't a zip");
            Refused(Patched(d, b => { int e = EndRecord(b); for (int i = 16; i < 20; i++) b[e + i] = 0xFF; }), "isn't a zip");
        });
        Run("card zip limits: a file that says it unpacks past any card is refused unread", delegate
        {
            string path = Patched(TempDir("zip-declared"), b =>
            {
                // The first directory record's uncompressed size.
                int at = BitConverter.ToInt32(b, EndRecord(b) + 16);
                b[at + 24] = 0; b[at + 25] = 0; b[at + 26] = 0; b[at + 27] = 0xF0;
            });
            Refused(path, "far too big");
        });
        Run("card zip order: nothing is hashed for a zip this house didn't sign", delegate
        {
            var spec = new ZipSpec { Payload = new byte[3 * 1024 * 1024] };
            int told = 0;
            Action<int> progress = percent => told++;
            var none = System.Threading.CancellationToken.None;
            string path = MakeZip(TempDir("zip-order"), spec);
            CardPackage p = CardZip.Open(path);
            Eq(0, p.EntryHashes.Count, "Open hashes nothing big");
            True(!p.ReadHashes.ContainsKey("domovoi/payload.tar.gz"), "nor reads the payload");
            ServerKey wrong = TestKey("ab:cd");
            wrong.Signed = delegate { return false; };
            Eq(CardZip.Origin.Altered, CardZip.Check(p, wrong, none, progress), "wrongly signed");
            Eq(CardZip.Origin.Unknown, CardZip.Check(p, null, none, progress), "no key to check with");
            CardPackage bare = CardZip.Open(MakeZip(TempDir("zip-order-bare"), new ZipSpec { Unsigned = true, Payload = spec.Payload }));
            Eq(CardZip.Origin.Unsigned, CardZip.Check(bare, TestKey("ab:cd"), none, progress), "unsigned");
            Eq(0, told, "no hashing");
            Eq(0, p.EntryHashes.Count + bare.EntryHashes.Count, "no hashes to write by");
            int last = 0;
            Eq(CardZip.Origin.ThisServer, CardZip.Check(p, TestKey("ab:cd"), none, percent => last = percent), "signed");
            Eq(100, last, "progress to 100");
        });
        Run("card zip order: checking can be stopped, and leaves nothing to write by", delegate
        {
            CardPackage p = CardZip.Open(MakeZip(TempDir("zip-stop"), new ZipSpec { Payload = new byte[3 * 1024 * 1024] }));
            var stop = new System.Threading.CancellationTokenSource();
            Throws<OperationCanceledException>(() => CardZip.Check(p, TestKey("ab:cd"), stop.Token, percent => stop.Cancel()), "stopped");
            Eq(0, p.EntryHashes.Count, "no hashes");
            string card = FlashedCard("stop-card", "x=1\n", "rootwait\n");
            Throws<CardWriteException>(() => CardWriter.Write(p, card, "k7tqmzr4wd", null), "an unchecked zip is never written");
            True(!Directory.Exists(Path.Combine(card, "domovoi")), "nothing on the card");
        });
        Run("card write: a swapped zip is never read past the size that was checked", delegate
        {
            var s = new HashingStream(new MemoryStream(new byte[10]), 9);
            Throws<CardWriteException>(() => s.CopyTo(new MemoryStream()), "one byte more than checked");
            new HashingStream(new MemoryStream(new byte[10]), 10).CopyTo(new MemoryStream());
        });
        Run("card zip order: a zip swapped between opening and checking is refused", delegate
        {
            string d = TempDir("zip-between");
            CardPackage p = CardZip.Open(MakeZip(d, new ZipSpec()));
            MakeZip(d, new ZipSpec { Ssid = "Domovoi-Setup-EVIL" });    // signed, another device-info.json
            Eq(CardZip.Origin.Altered, CardZip.Check(p, TestKey("ab:cd")), "what was shown isn't what was signed");
        });
        Run("card wizard: the check runs off the window's thread", delegate
        {
            var go = new System.Threading.ManualResetEvent(false);
            string zip = MakeZip(TempDir("zip-thread"), new ZipSpec());
            using (var w = new CardWizard("http://127.0.0.1:1", new FakeDrives(), TempDir("thread-downloads"), delegate { },
                delegate { go.WaitOne(20000); return TestKey("ab:cd"); }, new FakeKeys(), delegate { return null; }))
            {
                w.SetZip(zip);
                True(w.Checking && !w.ZipAccepted, "SetZip came back while the check waits");
                go.Set();
                w.WaitForCheck();
                True(w.ZipAccepted, "accepted: " + w.ZipResultText);
            }
        });
    }

    // Accepts nothing by itself: an impostor on one of Domovoi's ports.
    static int BytesSentTo(System.Net.Sockets.TcpListener l, out int connections)
    {
        int bytes = 0;
        connections = 0;
        var buf = new byte[4096];
        while (l.Pending())
            using (var c = l.AcceptTcpClient())
            {
                connections++;
                c.ReceiveTimeout = 5000;
                try
                {
                    int n;
                    while ((n = c.GetStream().Read(buf, 0, buf.Length)) > 0) bytes += n;
                }
                catch (IOException) { }
            }
        return bytes;
    }

    static void HouseDoorTests()
    {
        const int est = TcpRow.Established;
        Run("house door: only this end listed means the other end is in Linux", delegate
        {
            int pid;
            // Windows' table with the house in WSL (netstat, 2026-12-24):
            // the program's end of the connection and nothing else.
            Eq(DoorEnd.Linux, HouseDoor.Look(new[] { new TcpRow(61871, 6369, est, 1) }, 61871, 6369, out pid), "Domovoi");
            Eq(DoorEnd.WindowsProgram, HouseDoor.Look(new[] { new TcpRow(61871, 6369, est, 1), new TcpRow(6369, 61871, est, 42) }, 61871, 6369, out pid), "a Windows program holds the other end");
            Eq(42, pid, "and which");
            Eq(DoorEnd.WindowsProgram, HouseDoor.Look(new[] { new TcpRow(61871, 6369, 8, 1), new TcpRow(6369, 61871, 6, 42) }, 61871, 6369, out pid), "one that has closed its side");
        });
        Run("house door: a connection that closed or a table that says nothing is 'can't tell', not a program", delegate
        {
            int pid;
            Eq(DoorEnd.CantTell, HouseDoor.Look(new TcpRow[0], 61871, 6369, out pid), "reset before the table was read");
            Eq(DoorEnd.CantTell, HouseDoor.Look(new[] { new TcpRow(61871, 6369, 8, 1) }, 61871, 6369, out pid), "the house closed its end (restarting)");
            Eq(DoorEnd.CantTell, HouseDoor.Look(new[] { new TcpRow(61871, 6369, est, 1), new TcpRow(6369, 61871, TcpRow.TimeWait, 0) }, 61871, 6369, out pid), "an old connection's leftover");
        });
        Run("house door: when it can't tell, nothing is sent and nobody is accused", delegate
        {
            HouseDoor.Developer = false;
            var table = HouseDoor.Table;
            var l = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
            l.Start();
            try
            {
                string url = "http://127.0.0.1:" + Inv.S(((System.Net.IPEndPoint)l.LocalEndpoint).Port);
                foreach (Func<List<TcpRow>> broken in new Func<List<TcpRow>>[]
                    { () => new List<TcpRow>(), () => { throw new System.ComponentModel.Win32Exception(5); } })
                {
                    HouseDoor.Table = broken;
                    True(HouseDoor.Send("POST", url + "/api/auth/login", "{\"password\": \"x\"}", null, 3000, 100) == null, "no answer, not a refusal");
                    Eq(KeyProblem.Unreachable, new HttpCardKeys(url).Claim(new CardClaim { JobId = 17, Secret = GoodSecret }).Problem, "the card helper: unreachable");
                    Facts f = new Probe(null, url, url).Gather();
                    True(!f.Intruder && f.Web == WebFact.NoAnswer, "the icon: just no answer");
                    int connections;
                    Eq(0, BytesSentTo(l, out connections), "bytes it got");
                    True(connections >= 4, "tried again: " + Inv.S(connections));
                }
            }
            finally { HouseDoor.Table = table; l.Stop(); }
        });
        Run("house door: the program is named in the log", delegate
        {
            True(HouseDoor.ImageOf(System.Diagnostics.Process.GetCurrentProcess().Id).EndsWith(".exe", StringComparison.OrdinalIgnoreCase), "its file");
        });
        Run("house door: another program is told of only when two polls saw it", delegate
        {
            var twice = new SeenTwice();
            True(!twice.Confirm(true), "once");
            True(!twice.Confirm(false), "gone");
            True(!twice.Confirm(true), "once again");
            True(twice.Confirm(true), "twice running");
        });
        Run("house door: a developer run never skips the check on the installed house's ports", delegate
        {
            HouseDoor.Developer = true;
            try
            {
                True(!HouseDoor.Exempt(6369) && !HouseDoor.Exempt(6370), "the house's ports");
                True(HouseDoor.Exempt(7369), "a throwaway's");
                foreach (string spelled in new[] { "http://127.0.0.1:6369", "http://LOCALHOST:6369", "http://[::1]:6369", "http://127.1:6370" })
                    True(!HouseDoor.Exempt(new Uri(spelled).Port), spelled);
            }
            finally { HouseDoor.Developer = false; }
            True(!HouseDoor.Exempt(7369), "never outside a developer run");
        });
        Run("network mode: only mirrored is right, and only WSL's words count", delegate
        {
            Eq("nat", NetworkMode.Parse("nat\n"), "nat");
            Eq("mirrored", NetworkMode.Parse("mirrored"), "mirrored");
            True(NetworkMode.Parse("wslinfo: command not found") == null, "not an answer");
            True(NetworkMode.Wrong("nat") && NetworkMode.Wrong("virtioproxy") && NetworkMode.Wrong("none"), "wrong ones");
            True(!NetworkMode.Wrong("mirrored") && !NetworkMode.Wrong(null), "right, and unknown");
        });
        Run("network mode: only a first install is stopped, never an update of a house that ran", delegate
        {
            Func<string, object, Dictionary<string, object>> state = (k, v) => new Dictionary<string, object> { { k, v } };
            True(NetworkMode.StopsSetup("nat", new Dictionary<string, object>()), "a first install");
            True(NetworkMode.StopsSetup("nat", state("result", "failed")), "a first install tried again");
            True(!NetworkMode.StopsSetup("nat", state("result", "ok")), "an update: the last job worked");
            True(!NetworkMode.StopsSetup("nat", state("provisioned_once", true)), "after a failed update");
            True(!NetworkMode.StopsSetup("nat", state("head_verified", true)), "an older state file");
            True(!NetworkMode.StopsSetup("nat", null), "a state that can't be read");
            True(!NetworkMode.StopsSetup("mirrored", new Dictionary<string, object>()), "mirrored");
            True(!NetworkMode.StopsSetup(null, new Dictionary<string, object>()), "unknown");
        });
        Run("network mode: the icon and the card helper say it instead of 'another program'", delegate
        {
            string d = TempDir("network");
            NetworkMode.ReportPath = Path.Combine(d, "network.json");
            try
            {
                True(!NetworkMode.WrongNow(), "no report");
                File.WriteAllText(NetworkMode.ReportPath, NetworkMode.Render("nat", DateTime.UtcNow.AddHours(-1)));
                True(!NetworkMode.WrongNow(), "an old report");
                File.WriteAllText(NetworkMode.ReportPath, NetworkMode.Render("nat", DateTime.UtcNow));
                True(NetworkMode.WrongNow(), "nat");
                Verdict v = Status.Decide(new Facts { Service = ServiceFact.Running, Intruder = true, NetworkWrong = true }, DateTime.UtcNow, DateTime.UtcNow, Status.DefaultGrace);
                Eq(NetworkMode.Problem, v.Line, "the line");
                True(v.Line.Length <= 63, "fits the icon's tooltip");
                Eq(TrayState.Stopped, Status.Decide(new Facts { Service = ServiceFact.Stopped, NetworkWrong = true }, DateTime.UtcNow, DateTime.UtcNow, Status.DefaultGrace).State, "stopped is still stopped");
                using (var w = new CardWizard("http://127.0.0.1:1", new FakeDrives(), TempDir("network-downloads"), delegate { },
                    delegate { return null; }, new FakeKeys(), delegate { return null; }))
                {
                    w.Intruder = delegate { return true; };
                    w.SetZip(MakeZip(d, new ZipSpec()));
                    w.WaitForCheck();
                    True(w.ZipResultText.StartsWith(NetworkMode.Problem), w.ZipResultText);
                }
                Eq(NetworkMode.Problem + ", so nothing was sent.", CardKeyWords.Reason(KeyAnswer.Fail(KeyProblem.WrongNetwork)), "card key words");
            }
            finally { NetworkMode.ReportPath = null; }
        });
        Run("house door: a Windows program on the port is sent nothing, and nothing of its is taken", delegate
        {
            HouseDoor.Developer = false;
            var l = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
            l.Start();
            try
            {
                int port = ((System.Net.IPEndPoint)l.LocalEndpoint).Port;
                string url = "http://127.0.0.1:" + Inv.S(port);
                var keys = new HttpCardKeys(url);
                Eq(KeyProblem.NotDomovoi, keys.Claim(new CardClaim { JobId = 17, Secret = GoodSecret }).Problem, "the pass stays");
                KeyAnswer a = keys.AdminFetch(17, "Domovoi-Setup-3FA9", "the-admin-password");
                Eq(KeyProblem.NotDomovoi, a.Problem, "the admin password stays");
                Eq(CardKeyWords.NotDomovoi, CardKeyWords.Reason(a), "said plainly");
                True(Loopback.Send("POST", url + Loopback.ClaimPath, "{\"request_id\": \"r\"}", 3000) == null, "the core's routes");
                True(new HttpUpdateServer(url).State() == null, "no update state taken");
                True(Probe.ServerIdentity(url) == null, "no key taken");
                Facts f = new Probe(null, url, url).Gather();
                True(f.Intruder && !f.CoreReachable && f.Web == WebFact.NoAnswer, "the icon knows");
                True(HouseDoor.SomeoneElse(port), "nor is the page opened");
                int connections;
                Eq(0, BytesSentTo(l, out connections), "bytes it got");
                True(connections >= 5, "and it was really reached: " + Inv.S(connections));
            }
            finally { l.Stop(); }
        });
        Run("house door: the icon says another program has the port", delegate
        {
            Verdict v = Status.Decide(new Facts { Service = ServiceFact.Running, Intruder = true }, DateTime.UtcNow, DateTime.UtcNow, Status.DefaultGrace);
            Eq(TrayState.Problem, v.State, "at once, no grace");
            Eq("Another program is using Domovoi's port", v.Line, "words");
        });
        Run("house door: the card helper says so, and offers no sign-in", delegate
        {
            string zip = MakeZip(TempDir("zip-intruder"), new ZipSpec());
            using (var w = new CardWizard("http://127.0.0.1:1", new FakeDrives(), TempDir("intruder-downloads"), delegate { },
                delegate { return null; }, new FakeKeys(), delegate { return null; }))
            {
                w.Intruder = delegate { return true; };
                w.SetZip(zip);
                w.WaitForCheck();
                True(!w.ZipAccepted && w.ZipResultText.StartsWith("Another program on this PC is answering"), w.ZipResultText);
            }
        });
        Run("house door: a reply from a developer's Domovoi is read whole, chunked or not", delegate
        {
            using (var d = new FakeDashboard())
            {
                d.Answer = (k, bearer, body) => R(201, "{\"a\": \"" + new string('x', 20000) + "\"}");
                DoorReply r = HouseDoor.Send("GET", d.Url + "/x", null, null, 5000, 64 * 1024);
                True(!r.Refused && r.Status == 201 && r.Body.Length == 20009, "whole");
                Eq(100, HouseDoor.Send("GET", d.Url + "/x", null, null, 5000, 100).Body.Length, "no more than asked for");
            }
        });
    }

    static void CardKeys()
    {
        Run("card key: the zip's one-time pass is read and never copied to the card", delegate
        {
            var spec = new ZipSpec();
            spec.Extra.Add(ClaimEntry(17, "2026-10-23T12:00:00Z"));
            CardPackage p = CardZip.Open(MakeZip(TempDir("claim-zip"), spec));
            True(p.Claim != null, "claim read");
            Eq(17L, p.Claim.JobId, "job");
            Eq(GoodSecret, p.Claim.Secret, "secret");
            Eq(new DateTimeOffset(2026, 10, 23, 12, 0, 0, TimeSpan.Zero), p.Claim.ExpiresAt.Value, "expires");
            True(p.Files.All(x => x.Entry != "domovoi/claim.json"), "not copied");
            True(CardZip.DestFor("domovoi/claim.json") == null, "no place on the card");
            True(CardZip.Open(MakeZip(TempDir("noclaim-zip"), new ZipSpec())).Claim == null, "an older zip: no claim");
            var bad = new ZipSpec();
            bad.Extra.Add(new KeyValuePair<string, byte[]>("domovoi/claim.json", Encoding.UTF8.GetBytes("{\"schema\": 1, \"job_id\": 3, \"secret\": \"short\"}")));
            True(CardZip.Open(MakeZip(TempDir("badclaim-zip"), bad)).Claim == null, "a claim of the wrong shape is left out, the files still open");
        });
        Run("card key: a pass that works means no password step", delegate
        {
            var spec = new ZipSpec();
            spec.Extra.Add(ClaimEntry(17, Tomorrow()));
            var keys = new FakeKeys();
            using (CardWizard w = WizardAtCard(spec, keys, delegate { Fail("asked for the admin password"); return null; }))
            {
                w.ClickNext();
                Eq(CardStep.Write, w.Step, "straight to writing");
                True(w.KeyFetched && w.Key.Psk == "k7tqmzr4wd", "the server's password");
                Eq(1, keys.Claims, "asked once");
                Eq(17L, keys.LastJob, "for this build");
                w.ClickBack();
                Eq(CardStep.Card, w.Step, "back skips the password step");
                w.ClickNext();
                Eq(1, keys.Claims, "not asked again: the pass is spent and the password kept");
            }
        });
        Run("card key: every reason it fails is said in plain words, then the password step", delegate
        {
            var cases = new[]
            {
                new { P = KeyProblem.Used, Words = "This card's one-time pass was already used.", Admin = true, Retry = false },
                new { P = KeyProblem.Expired, Words = "This card was prepared more than a day ago, so its pass expired.", Admin = true, Retry = false },
                new { P = KeyProblem.Forgotten, Words = "Your Domovoi server restarted since this card was prepared, so it no longer has the password.", Admin = true, Retry = false },
                new { P = KeyProblem.Unreachable, Words = "Can't reach your Domovoi server.", Admin = true, Retry = true },
                new { P = KeyProblem.Refused, Words = "Your Domovoi server didn't accept this card's one-time pass.", Admin = true, Retry = false },
            };
            foreach (var c in cases)
            {
                var spec = new ZipSpec();
                spec.Extra.Add(ClaimEntry(17, Tomorrow()));
                var keys = new FakeKeys { ClaimAnswer = KeyAnswer.Fail(c.P) };
                using (CardWizard w = WizardAtCard(spec, keys, delegate { return null; }))
                {
                    w.ClickNext();
                    Eq(CardStep.Password, w.Step, c.P + ": the password step");
                    Eq(c.Words, w.KeyReasonText, c.P + ": the reason");
                    Eq(c.Admin, w.AdminOffered, c.P + ": admin sign-in offered");
                    Eq(c.Retry, w.RetryOffered, c.P + ": try again offered");
                    True(w.KeyNextText.Contains("type the password the dashboard showed"), c.P + ": typing it is the last way");
                    if (c.P != KeyProblem.Unreachable)
                        True(w.KeyNextText.Contains("Sign in as admin to fetch it, or prepare the card again on the dashboard."), c.P + ": what to do next");
                    else
                        True(w.KeyNextText.Contains("Check that Domovoi is running"), "unreachable: check it's running");
                    w.SetPassword("k7tqmzr4wd");
                    w.ClickNext();
                    Eq(CardStep.Write, w.Step, c.P + ": typing it still works");
                }
            }
        });
        Run("card key: files without a pass ask for the password, and signing in can't help", delegate
        {
            var keys = new FakeKeys();
            using (CardWizard w = WizardAtCard(new ZipSpec(), keys, delegate { Fail("asked"); return null; }))
            {
                w.ClickNext();
                Eq(CardStep.Password, w.Step, "the password step");
                Eq("These card files are from an older Domovoi, so they don't carry a one-time pass.", w.KeyReasonText, "the reason");
                True(!w.AdminOffered, "no admin sign-in without a build number");
                Eq(0, keys.Claims, "the server isn't asked");
            }
        });
        Run("card key: a pass past its time is expired without asking the server", delegate
        {
            var spec = new ZipSpec();
            spec.Extra.Add(ClaimEntry(17, DateTime.UtcNow.AddHours(-1).ToString("yyyy-MM-ddTHH:mm:ssZ", System.Globalization.CultureInfo.InvariantCulture)));
            var keys = new FakeKeys();
            using (CardWizard w = WizardAtCard(spec, keys, delegate { return null; }))
            {
                w.ClickNext();
                Eq(CardKeyWords.Expired, w.KeyReasonText, "expired");
                Eq(0, keys.Claims, "not asked");
            }
        });
        Run("card key: signing in as admin fetches it, a wrong password says so, cancelling changes nothing", delegate
        {
            var spec = new ZipSpec();
            spec.Extra.Add(ClaimEntry(17, Tomorrow()));
            var keys = new FakeKeys { ClaimAnswer = KeyAnswer.Fail(KeyProblem.Forgotten) };
            string typed = null;
            using (CardWizard w = WizardAtCard(spec, keys, delegate { return typed; }))
            {
                w.ClickNext();
                Eq(CardStep.Password, w.Step, "the password step");
                w.SignInAndFetch();                                  // cancelled
                Eq(0, keys.AdminFetches, "cancelled: nothing asked");
                Eq(CardStep.Password, w.Step, "cancelled: still here");

                typed = "not-it";
                keys.AdminAnswer = KeyAnswer.Fail(KeyProblem.WrongPassword, "wrong password");
                w.SignInAndFetch();
                Eq("wrong password", w.KeyReasonText, "the dashboard's words");
                True(w.AdminOffered, "can sign in again");
                Eq(CardStep.Password, w.Step, "still here");

                keys.AdminAnswer = KeyAnswer.Fail(KeyProblem.Unrecoverable);
                w.SignInAndFetch();
                Eq("Your Domovoi server can't recover this card's password. Prepare the card again on the dashboard.", w.KeyReasonText, "can't recover");
                True(!w.AdminOffered, "signing in again can't help");

                typed = "the-admin-password";
                keys.AdminAnswer = KeyAnswer.Got("m3n4p5q6r7", true);
                w.SignInAndFetch();
                Eq(CardStep.Write, w.Step, "fetched: on to writing");
                True(w.KeyFetched && w.Key.Psk == "m3n4p5q6r7" && w.Key.Reissued, "a new password");
                Eq("the-admin-password", keys.LastAdminPassword, "the typed admin password, passed through");
                Eq("Domovoi-Setup-3FA9", keys.LastSsid, "for this card's network");
                Eq(17L, keys.LastJob, "for this build");
            }
        });
        Run("card key: a password the card can't use is refused", delegate
        {
            var spec = new ZipSpec();
            spec.Extra.Add(ClaimEntry(17, Tomorrow()));
            var keys = new FakeKeys { ClaimAnswer = KeyAnswer.Got("not one!", false) };
            using (CardWizard w = WizardAtCard(spec, keys, delegate { return null; }))
            {
                w.ClickNext();
                Eq(CardStep.Password, w.Step, "the password step");
                Eq(CardKeyWords.Refused, w.KeyReasonText, "refused");
            }
        });
        Run("card key: the fetched password is the one written to the card", delegate
        {
            var spec = new ZipSpec();
            spec.Extra.Add(ClaimEntry(17, Tomorrow()));
            CardPackage p = Checked(MakeZip(TempDir("fetched-zip"), spec));
            KeyAnswer a = CardKeyFlow.Fetch(new FakeKeys(), p, DateTimeOffset.UtcNow);
            string card = FlashedCard("fetched-card", GoldenInput("bookworm stock", "config"), GoldenInput("bookworm stock", "cmdline"));
            CardWriter.Write(p, card, a.Psk, null);
            True(File.ReadAllBytes(Path.Combine(card, "domovoi", "ap.json")).SequenceEqual(ApJson.Bytes("Domovoi-Setup-3FA9", "k7tqmzr4wd")), "ap.json");
            True(!File.Exists(Path.Combine(card, "domovoi", "claim.json")), "no claim on the card");
        });
        CardKeysConsole();
        CardKeysHttp();
    }

    static readonly string GoodUserconf = "domovoi:$6$abcdefgh12345678$" + new string('a', 40) + new string('B', 40) + "./0123" + "\n";

    static KeyAnswer Reissued()
    {
        KeyAnswer a = KeyAnswer.Got("m3n4p5q6r7", true);
        a.ConsoleUser = "domovoi";
        a.ConsolePassword = "c0nsolepw";
        a.Userconf = GoodUserconf;
        return a;
    }

    static void CardKeysConsole()
    {
        Run("card key: the card files name their dashboard build (number, board, mic board, time)", delegate
        {
            var spec = new ZipSpec();
            spec.Extra.Add(ClaimEntry(17, Tomorrow()));
            CardPackage p = CardZip.Open(MakeZip(TempDir("job-zip"), spec));
            True(p.JobLine().StartsWith("Dashboard build #17 \u00B7 pi02w \u00B7 respeaker_2mic_hat_v2, built "), p.JobLine());
            True(p.Summary().StartsWith(p.JobLine()), "the zip page leads with it");
            True(CardZip.Open(MakeZip(TempDir("job-old-zip"), new ZipSpec())).JobLine().StartsWith("Dashboard build pi02w \u00B7 "), "an older zip: no number");
            var keys = new FakeKeys { ClaimAnswer = KeyAnswer.Fail(KeyProblem.Forgotten) };
            using (CardWizard w = WizardAtCard(spec, keys, delegate { return null; }))
            {
                w.ClickNext();
                Eq(p.JobLine() + ".", w.JobText, "the password step names it");
                w.GoTo(CardStep.Done);
                True(w.DoneText.Contains(p.JobLine()), "so does the last step");
            }
        });
        Run("card key: an admin sign-in after a restart brings a new console login, written and checked", delegate
        {
            var spec = new ZipSpec();
            spec.Extra.Add(ClaimEntry(17, Tomorrow()));
            var keys = new FakeKeys { ClaimAnswer = KeyAnswer.Fail(KeyProblem.Forgotten), AdminAnswer = Reissued() };
            using (CardWizard w = WizardAtCard(spec, keys, delegate { return "admin-pw"; }))
            {
                w.ClickNext();
                w.SignInAndFetch();
                Eq(CardStep.Write, w.Step, "on to writing");
                True(w.WriteLeadText.Contains("m3n4p5q6r7") && w.WriteLeadText.Contains("domovoi / c0nsolepw"), "both shown: " + w.WriteLeadText);
                w.GoTo(CardStep.Done);
                True(w.DoneText.Contains("New console login (it replaces the one shown before): domovoi / c0nsolepw."), "done names it");
            }
            CardPackage p = Checked(MakeZip(TempDir("relogin-zip"), spec));
            string card = FlashedCard("relogin-card", GoldenInput("bookworm stock", "config"), GoldenInput("bookworm stock", "cmdline"));
            CardWriteResult r = CardWriter.Write(p, card, "m3n4p5q6r7", GoodUserconf, null);
            True(File.ReadAllBytes(Path.Combine(card, "userconf.txt")).SequenceEqual(new UTF8Encoding(false).GetBytes(GoodUserconf)), "the new hash, not the zip's");
            True(r.Checked.Contains("userconf.txt"), "read back and checked");
            Eq(1, r.Written.Count(x => x == "userconf.txt"), "written once");
        });
        Run("card key: the zip's own console login is kept, and checked, on the one-time-pass path", delegate
        {
            var spec = new ZipSpec();
            spec.Extra.Add(ClaimEntry(17, Tomorrow()));
            var keys = new FakeKeys();
            using (CardWizard w = WizardAtCard(spec, keys, delegate { return null; }))
            {
                w.ClickNext();
                True(w.KeyFetched && w.Key.Userconf == null && !w.Key.Reissued, "no new login");
                True(!w.WriteLeadText.Contains("console login"), "none mentioned");
            }
            CardPackage p = Checked(MakeZip(TempDir("keep-zip"), spec));
            string card = FlashedCard("keep-card", GoldenInput("bookworm stock", "config"), GoldenInput("bookworm stock", "cmdline"));
            CardWriteResult r = CardWriter.Write(p, card, "k7tqmzr4wd", null, null);
            Eq("domovoi:$6$salt$hash\n", File.ReadAllText(Path.Combine(card, "userconf.txt")), "the zip's userconf.txt");
            True(r.Checked.Contains("userconf.txt"), "read back and checked");
        });
        Run("card key: a userconf line a Pi can't use is refused before anything is written", delegate
        {
            CardPackage p = Checked(MakeZip(TempDir("badlogin-zip"), new ZipSpec()));
            string card = FlashedCard("badlogin-card", "x=1\n", "rootwait\n");
            foreach (string bad in new[] { "domovoi:$1$abc$def\n", "domovoi:" + GoodUserconf.Substring(8).TrimEnd('\n'), "root:x\n", GoodUserconf + "more\n" })
                Throws<CardWriteException>(() => CardWriter.Write(p, card, "k7tqmzr4wd", bad, null), "refused: " + bad);
            True(!Directory.Exists(Path.Combine(card, "domovoi")), "nothing written");
            KeyAnswer a = Reissued();
            a.Userconf = "domovoi:plain\n";
            var spec = new ZipSpec();
            spec.Extra.Add(ClaimEntry(17, Tomorrow()));
            Eq(KeyProblem.Refused, CardKeyFlow.FetchAsAdmin(new FakeKeys { AdminAnswer = a }, CardZip.Open(MakeZip(TempDir("badlogin2-zip"), spec)), "pw").Problem, "the answer is refused too");
        });
        Run("card key: no console login could be made: the card keeps the zip's and says so", delegate
        {
            var spec = new ZipSpec();
            spec.Extra.Add(ClaimEntry(17, Tomorrow()));
            var keys = new FakeKeys { ClaimAnswer = KeyAnswer.Fail(KeyProblem.Forgotten), AdminAnswer = KeyAnswer.Got("m3n4p5q6r7", true) };
            using (CardWizard w = WizardAtCard(spec, keys, delegate { return "admin-pw"; }))
            {
                w.ClickNext();
                w.SignInAndFetch();
                True(w.WriteLeadText.Contains("couldn't be made again"), w.WriteLeadText);
            }
        });
    }

    // -- HttpCardKeys against a pretend dashboard on loopback -----------------

    sealed class FakeDashboard : IDisposable
    {
        readonly System.Net.Sockets.TcpListener listener;
        readonly System.Threading.Thread thread;
        public readonly List<string> Seen = new List<string>();     // "METHOD path auth? body"
        public Func<string, string, string, KeyValuePair<int, string>> Answer;   // (method+path, bearer, body)
        public string Url { get { return "http://127.0.0.1:" + Inv.S(((System.Net.IPEndPoint)listener.LocalEndpoint).Port); } }

        public FakeDashboard()
        {
            // This pretend dashboard is a Windows program, as a developer's is.
            HouseDoor.Developer = true;
            listener = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
            listener.Start();
            thread = new System.Threading.Thread(Loop) { IsBackground = true };
            thread.Start();
        }

        void Loop()
        {
            while (true)
            {
                System.Net.Sockets.TcpClient c;
                try { c = listener.AcceptTcpClient(); } catch (Exception) { return; }
                using (c)
                using (var s = c.GetStream())
                {
                    var head = new StringBuilder();
                    int b;
                    while ((b = s.ReadByte()) >= 0)
                    {
                        head.Append((char)b);
                        if (head.Length >= 4 && head.ToString(head.Length - 4, 4) == "\r\n\r\n") break;
                    }
                    string[] lines = head.ToString().Split(new[] { "\r\n" }, StringSplitOptions.None);
                    string[] first = lines[0].Split(' ');
                    int length = 0; string bearer = null; bool xrw = false;
                    foreach (string l in lines)
                    {
                        int i = l.IndexOf(':');
                        if (i < 0) continue;
                        string k = l.Substring(0, i).Trim().ToLowerInvariant(), v = l.Substring(i + 1).Trim();
                        if (k == "content-length") length = int.Parse(v);
                        if (k == "authorization" && v.StartsWith("Bearer ")) bearer = v.Substring(7);
                        if (k == "x-requested-with") xrw = true;
                    }
                    var body = new byte[length];
                    int got = 0;
                    while (got < length) { int n = s.Read(body, got, length - got); if (n <= 0) break; got += n; }
                    string text = Encoding.UTF8.GetString(body);
                    string key = first[0] + " " + first[1];
                    lock (Seen) Seen.Add(key + (bearer != null ? " bearer=" + bearer : "") + (xrw ? "" : " NO-XRW"));
                    KeyValuePair<int, string> a = Answer(key, bearer, text);
                    byte[] payload = Encoding.UTF8.GetBytes(a.Value);
                    byte[] reply = Encoding.ASCII.GetBytes("HTTP/1.1 " + Inv.S(a.Key) + " X\r\nContent-Type: application/json\r\nContent-Length: " + Inv.S(payload.Length) + "\r\nConnection: close\r\n\r\n");
                    s.Write(reply, 0, reply.Length);
                    s.Write(payload, 0, payload.Length);
                }
            }
        }

        public void Dispose() { listener.Stop(); HouseDoor.Developer = false; }
    }

    static KeyValuePair<int, string> R(int status, string json) { return new KeyValuePair<int, string>(status, json); }

    static void CardKeysHttp()
    {
        var claim = new CardClaim { JobId = 17, Secret = GoodSecret };
        Run("card key http: the pass is traded for the password, and every refusal is named", delegate
        {
            using (var d = new FakeDashboard())
            {
                string reason = null;
                d.Answer = (k, bearer, body) =>
                {
                    if (k != "POST /api/satellites/media/claim") return R(404, "{}");
                    True(body.Contains("\"job_id\": 17") && body.Contains(GoodSecret), "the pass is sent");
                    return reason == null
                        ? R(200, "{\"ap\": {\"ssid\": \"Domovoi-Setup-3FA9\", \"psk\": \"k7tqmzr4wd\"}}")
                        : R(reason == "used" ? 409 : reason == "invalid" ? 403 : 410, "{\"detail\": \"x\", \"reason\": \"" + reason + "\"}");
                };
                var keys = new HttpCardKeys(d.Url);
                KeyAnswer a = keys.Claim(claim);
                True(a.Ok && a.Psk == "k7tqmzr4wd", "got it");
                reason = "used"; Eq(KeyProblem.Used, keys.Claim(claim).Problem, "used");
                reason = "expired"; Eq(KeyProblem.Expired, keys.Claim(claim).Problem, "expired");
                reason = "forgotten"; Eq(KeyProblem.Forgotten, keys.Claim(claim).Problem, "forgotten");
                reason = "invalid"; Eq(KeyProblem.Refused, keys.Claim(claim).Problem, "invalid");
                reason = "not_local"; Eq(KeyProblem.Refused, keys.Claim(claim).Problem, "not local");
                True(d.Seen.All(s => !s.Contains("NO-XRW")), "every write carries X-Requested-With");
            }
        });
        Run("card key http: nobody answering is unreachable", delegate
        {
            int port;
            var l = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
            l.Start(); port = ((System.Net.IPEndPoint)l.LocalEndpoint).Port; l.Stop();
            var keys = new HttpCardKeys("http://127.0.0.1:" + Inv.S(port));
            Eq(KeyProblem.Unreachable, keys.Claim(claim).Problem, "claim");
            Eq(KeyProblem.Unreachable, keys.AdminFetch(17, "Domovoi-Setup-3FA9", "pw").Problem, "admin");
        });
        Run("card key http: an admin sign-in reads the build's password, then signs out", delegate
        {
            using (var d = new FakeDashboard())
            {
                d.Answer = (k, bearer, body) =>
                {
                    if (k == "POST /api/auth/login") return body.Contains("\"right one\"") ? R(200, "{\"ok\": true, \"token\": \"T0K\"}") : R(401, "{\"detail\": \"wrong password\"}");
                    if (k == "GET /api/satellites/media/jobs/17/credentials" && bearer == "T0K") return R(200, "{\"ap\": {\"ssid\": \"Domovoi-Setup-3FA9\", \"psk\": \"k7tqmzr4wd\"}, \"console\": {\"username\": \"domovoi\", \"password\": \"orig1nalpw\"}}");
                    if (k == "POST /api/auth/logout" && bearer == "T0K") return R(200, "{\"ok\": true}");
                    return R(500, "{}");
                };
                var keys = new HttpCardKeys(d.Url);
                KeyAnswer bad = keys.AdminFetch(17, "Domovoi-Setup-3FA9", "nope");
                Eq(KeyProblem.WrongPassword, bad.Problem, "wrong password");
                Eq("wrong password", CardKeyWords.Reason(bad), "the dashboard's words");
                d.Seen.Clear();
                KeyAnswer a = keys.AdminFetch(17, "Domovoi-Setup-3FA9", "right one");
                True(a.Ok && a.Psk == "k7tqmzr4wd" && !a.Reissued, "the build's password");
                True(a.ConsolePassword == "orig1nalpw" && a.Userconf == null, "the build's console login: the zip's userconf.txt stays");
                SeqEq(new[] { "POST /api/auth/login", "GET /api/satellites/media/jobs/17/credentials bearer=T0K", "POST /api/auth/logout bearer=T0K" }, d.Seen, "sign in, read, sign out");
            }
        });
        Run("card key http: after a restart the admin gets a new password, or is told it can't be had", delegate
        {
            using (var d = new FakeDashboard())
            {
                bool recoverable = true;
                d.Answer = (k, bearer, body) =>
                {
                    if (k == "POST /api/auth/login") return R(200, "{\"ok\": true, \"token\": \"T0K\"}");
                    if (k == "GET /api/satellites/media/jobs/17/credentials") return R(404, "{\"detail\": \"credentials aren't in memory any more\"}");
                    if (k == "POST /api/satellites/media/jobs/17/setup-key")
                    {
                        True(body.Contains("\"ssid\": \"Domovoi-Setup-3FA9\""), "the card's network");
                        return recoverable ? R(200, "{\"ap\": {\"ssid\": \"Domovoi-Setup-3FA9\", \"psk\": \"m3n4p5q6r7\"}, \"console\": {\"username\": \"domovoi\", \"password\": \"c0nsolepw\"}, \"userconf\": " + HttpCardKeys.Quote(GoodUserconf) + ", \"reissued\": true}") : R(404, "{\"detail\": \"no\"}");
                    }
                    if (k == "POST /api/auth/logout") return R(200, "{}");
                    return R(500, "{}");
                };
                var keys = new HttpCardKeys(d.Url);
                KeyAnswer a = keys.AdminFetch(17, "Domovoi-Setup-3FA9", "pw");
                True(a.Ok && a.Psk == "m3n4p5q6r7" && a.Reissued, "a new password");
                True(a.ConsoleUser == "domovoi" && a.ConsolePassword == "c0nsolepw" && a.Userconf == GoodUserconf, "and a new console login with its userconf.txt line");
                True(d.Seen.Last().StartsWith("POST /api/auth/logout"), "signed out");
                recoverable = false;
                d.Seen.Clear();
                Eq(KeyProblem.Unrecoverable, keys.AdminFetch(17, "Domovoi-Setup-3FA9", "pw").Problem, "can't be had");
                True(d.Seen.Last().StartsWith("POST /api/auth/logout"), "signed out after a failure too");
            }
        });
        Run("card key http: a login made again earlier is fetched from setup-key, which carries its userconf line", delegate
        {
            using (var d = new FakeDashboard())
            {
                d.Answer = (k, bearer, body) =>
                {
                    if (k == "POST /api/auth/login") return R(200, "{\"ok\": true, \"token\": \"T0K\"}");
                    if (k == "GET /api/satellites/media/jobs/17/credentials") return R(200, "{\"ap\": {\"ssid\": \"Domovoi-Setup-3FA9\", \"psk\": \"m3n4p5q6r7\"}, \"console\": {\"username\": \"domovoi\", \"password\": \"c0nsolepw\"}, \"reissued\": true}");
                    if (k == "POST /api/satellites/media/jobs/17/setup-key") return R(200, "{\"ap\": {\"ssid\": \"Domovoi-Setup-3FA9\", \"psk\": \"m3n4p5q6r7\"}, \"console\": {\"username\": \"domovoi\", \"password\": \"c0nsolepw\"}, \"userconf\": " + HttpCardKeys.Quote(GoodUserconf) + ", \"reissued\": true}");
                    if (k == "POST /api/auth/logout") return R(200, "{}");
                    return R(500, "{}");
                };
                KeyAnswer a = new HttpCardKeys(d.Url).AdminFetch(17, "Domovoi-Setup-3FA9", "pw");
                True(a.Ok && a.Reissued && a.Userconf == GoodUserconf, "the same new login, with its line");
                True(d.Seen.Any(x => x.StartsWith("POST /api/satellites/media/jobs/17/setup-key")), "asked setup-key");
            }
        });
        Run("card key http: a throttled sign-in shows the server's words", delegate
        {
            using (var d = new FakeDashboard())
            {
                d.Answer = (k, bearer, body) => R(429, "{\"detail\": \"too many failed attempts - wait 30 s\"}");
                KeyAnswer a = new HttpCardKeys(d.Url).AdminFetch(17, "Domovoi-Setup-3FA9", "pw");
                Eq(KeyProblem.SignInRefused, a.Problem, "refused");
                Eq("too many failed attempts - wait 30 s", CardKeyWords.Reason(a), "words");
            }
        });
        Run("card key http: JSON strings are escaped", delegate
        {
            Eq("\"a\\\"b\\\\c\\u000a\"", HttpCardKeys.Quote("a\"b\\c\n"), "quote");
        });
    }
}
