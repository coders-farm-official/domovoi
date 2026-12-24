// The card files the dashboard builds (Settings > Rooms > prepare
// satellite media > the zip download), read and checked before anything
// goes near a card. The server writes the zip in
// domovoi/satellite_media/builder.py: README.txt, config.txt and
// cmdline.txt (only Domovoi's additions), userconf.txt (the console
// password's hash) and domovoi/ (firstrun.sh, payload.tar.gz,
// payload.sha256, build-info.json, device-info.json,
// server-identity.json, and claim.json on a Wi-Fi setup card). No
// passwords: the setup network's one is fetched from the Domovoi on this PC
// with claim.json's one-time pass (CardKeys), or typed in the card helper,
// and domovoi/ap.json is written from it. claim.json never goes on the card.
//
// Refused: anything that isn't a zip of that shape, a payload whose
// SHA-256 isn't the one payload.sha256 names, a board this helper doesn't
// know, and any name that could land outside the card's folder. And, before
// a card is written (CardZip.Check, WIN-6): a zip the Domovoi on this PC did
// not sign. domovoi/card-manifest.json lists every file in the zip with its
// SHA-256 and domovoi/card-manifest.sig is the house's Ed25519 signature
// over it (domovoi/satellite_media/overlay.py, sign_card_zip); neither goes
// on the card.
//
// The order, so a huge or hostile file costs little: its size on disk, the
// size of its directory and its count of names (before .NET reads them),
// the names and the small files (Open); then the signature over the
// manifest; and only for a zip this house signed, the hashing of what is in
// it (Check). No size a zip declares is trusted: what is read is counted.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;

namespace Domovoi.Windows.Tray
{
    public sealed class CardZipException : Exception
    {
        public CardZipException(string message) : base(message) { }
    }

    public sealed class CardFile
    {
        public string Entry;        // the name in the zip
        public string Dest;         // the path on the card, relative, with '\'
        public long Size;
    }

    public sealed class CardPackage
    {
        public string ZipPath;
        public string Board;
        public string BoardLabel;
        public string BootMarker;   // the board's .dtb on a flashed card
        public string MicProfile;
        public string SetupTransport;  // "portal" or "usb"
        public string ApSsid;       // portal cards: the setup network's name
        public string BuiltAt;
        public bool Offline;
        public string ConfigBlock;
        public List<string> CmdlineTokens;
        public string PayloadSha256;
        public string ServerFingerprint;   // domovoi/server-identity.json, or null
        public CardClaim Claim;            // domovoi/claim.json, or null (a USB card, an older zip)
        public byte[] Manifest;            // domovoi/card-manifest.json as it is in the zip, or null
        public byte[] Signature;           // domovoi/card-manifest.sig decoded, or null
        // Every name in the zip, and the SHA-256 of each small file Open
        // read, as it read it.
        public HashSet<string> Names = new HashSet<string>(StringComparer.Ordinal);
        public Dictionary<string, string> ReadHashes = new Dictionary<string, string>(StringComparer.Ordinal);
        // SHA-256 of every signed file, by its name in the zip: filled only
        // by CardZip.Check, and only for a zip this house signed.
        public Dictionary<string, string> EntryHashes = new Dictionary<string, string>(StringComparer.Ordinal);
        public List<CardFile> Files = new List<CardFile>();

        public bool IsPortal { get { return SetupTransport == "portal"; } }

        public long CopyBytes
        {
            get { long n = 0; foreach (CardFile f in Files) n += f.Size; return n; }
        }

        public string Summary()
        {
            return JobLine() + ". For " + BoardLabel + (IsPortal ? ", set up over Wi-Fi (" + ApSsid + ")" : ", adopted over USB")
                + ". " + CardZip.Mib(CopyBytes) + " to copy.";
        }

        public string When()
        {
            DateTimeOffset t;
            if (DateTimeOffset.TryParseExact(BuiltAt, "yyyy-MM-ddTHH:mm:sszzz", CultureInfo.InvariantCulture, DateTimeStyles.None, out t)
                || DateTimeOffset.TryParse(BuiltAt, CultureInfo.InvariantCulture, DateTimeStyles.None, out t))
                return t.LocalDateTime.ToString("d MMM yyyy, HH:mm", CultureInfo.CurrentCulture);
            return BuiltAt;
        }

        // Which dashboard build these files are, the way its row in Settings >
        // Rooms > prepare satellite media reads (#17, pi02w,
        // respeaker_2mic_hat_v2, joined by middle dots), and when (the row's
        // time, on hover there).
        // The number comes from the one-time pass; older files have none.
        public string JobLine()
        {
            return "Dashboard build " + (Claim != null ? "#" + Inv.S(Claim.JobId) + " \u00B7 " : "") + Board + " \u00B7 " + MicProfile + ", built " + When();
        }
    }

    // The Domovoi on this PC, as its dashboard's /api/health says: its
    // fingerprint, and whether a signature over some bytes is its own.
    public sealed class ServerKey
    {
        public string Fingerprint;
        public Func<byte[], byte[], bool> Signed;   // (message, signature)

        // From /api/health's "identity" object, or null without a key.
        public static ServerKey From(Dictionary<string, object> identity)
        {
            string fingerprint = Json.Str(identity, "fingerprint");
            string key = Json.Str(identity, "public_key");
            if (string.IsNullOrEmpty(fingerprint) || string.IsNullOrEmpty(key)) return null;
            byte[] pub;
            try { pub = Convert.FromBase64String(key); }
            catch (FormatException) { return null; }
            if (pub.Length != Ed25519.PublicKeyBytes) return null;
            return new ServerKey { Fingerprint = fingerprint, Signed = delegate (byte[] message, byte[] sig) { return Ed25519.Verify(pub, message, sig); } };
        }
    }

    public static class CardZip
    {
        public const string NamePattern = "domovoi-satellite-overlay*.zip";
        public const string Readme = "README.txt";
        public const string ApJson = "domovoi/ap.json";
        public const string ClaimJson = "domovoi/claim.json";
        public const string ManifestJson = "domovoi/card-manifest.json";
        public const string ManifestSig = "domovoi/card-manifest.sig";
        // server_identity.py CARD_ZIP_CONTEXT, and the newline after it.
        public const string SignContext = "domovoi-card-zip-v1\n";
        // What a card's files can be: they have to fit on its boot partition,
        // which Raspberry Pi OS makes 512 MB. These are far past that.
        public const long FileMax = 1024L * 1024 * 1024;           // the zip on disk
        public const long ContentMax = 2048L * 1024 * 1024;        // what it unpacks to
        public const int EntryMax = 64;                            // a card zip holds about 14
        public const int DirectoryMax = 64 * 1024;                 // the zip's list of names
        const string TooBig = "That zip is far too big to be Domovoi's.";
        const string NotAZip = "That file isn't a zip (or it's damaged). Download the card files again from the dashboard.";
        const string Damaged = "Part of that zip is damaged. Download the card files again from the dashboard.";
        static readonly Regex ClaimSecret = new Regex(@"^[A-Za-z0-9_-]{32,200}\z");

        // The boards the server prepares cards for (boards.py, BOARDS with
        // supported=True), with the file a flashed card of each carries.
        public static readonly Dictionary<string, string[]> Boards = new Dictionary<string, string[]>
        {
            { "pi02w", new[] { "Raspberry Pi Zero 2 W (and Pi 3/4/5)", "bcm2710-rpi-zero-2-w.dtb" } },
        };

        static readonly Regex Sha256Line = new Regex(@"^([0-9a-f]{64})[ \t]+\*?payload\.tar\.gz\s*\z");
        static readonly Regex PlainName = new Regex(@"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}\z");
        static readonly Regex Ssid = new Regex(@"^[\x21-\x7e]([\x20-\x7e]{0,30}[\x21-\x7e])?\z");
        // Names Windows keeps for devices, with or without an extension.
        static readonly Regex DeviceName = new Regex(@"^(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(\..*)?\z", RegexOptions.IgnoreCase);

        public static string Mib(long bytes)
        {
            return Inv.S((bytes + 1024 * 1024 - 1) / (1024 * 1024)) + " MB";
        }

        // The newest card zip in a folder (a browser names a second
        // download "domovoi-satellite-overlay (1).zip"), or null.
        public static string Newest(string folder)
        {
            if (string.IsNullOrEmpty(folder) || !Directory.Exists(folder)) return null;
            string best = null;
            DateTime bestTime = DateTime.MinValue;
            try
            {
                foreach (string f in Directory.GetFiles(folder, NamePattern, SearchOption.TopDirectoryOnly))
                {
                    if (!f.EndsWith(".zip", StringComparison.OrdinalIgnoreCase)) continue;
                    DateTime t = File.GetLastWriteTimeUtc(f);
                    if (best == null || t > bestTime) { best = f; bestTime = t; }
                }
            }
            catch (IOException) { return null; }
            catch (UnauthorizedAccessException) { return null; }
            return best;
        }

        // Where a name in the zip goes on the card, or null for a name the
        // card doesn't get (the README, the two files merged instead of
        // copied). Throws for a name no Domovoi zip has.
        public static string DestFor(string entry)
        {
            if (entry == Readme || entry == "config.txt" || entry == "cmdline.txt") return null;
            if (entry == ManifestJson || entry == ManifestSig) return null;
            if (entry == "userconf.txt") return "userconf.txt";
            if (entry.StartsWith("domovoi/", StringComparison.Ordinal))
            {
                string name = entry.Substring(8);
                if (PlainName.IsMatch(name) && !DeviceName.IsMatch(name) && !name.EndsWith(".", StringComparison.Ordinal))
                    return name == "ap.json" || name == "console.json" || name == "claim.json" ? null : "domovoi\\" + name;
            }
            throw new CardZipException("This zip holds \"" + entry + "\", which a Domovoi card zip never does. Download the card files again from the dashboard.");
        }

        // Open: the zip's shape, names and small files, nothing big read or
        // hashed (Check does that), with any failure (a damaged entry, an
        // odd compression, a file in use) as a CardZipException the window
        // can show.
        public static CardPackage Open(string path)
        {
            return Guarded(delegate { return OpenChecked(path); });
        }

        static T Guarded<T>(Func<T> read)
        {
            try { return read(); }
            catch (CardZipException) { throw; }
            catch (InvalidDataException) { throw new CardZipException(Damaged); }
            catch (NotSupportedException) { throw new CardZipException("That zip uses a kind of compression Domovoi's zips never use. Download the card files again from the dashboard."); }
            catch (IOException e) { throw new CardZipException("Can't read that file: " + e.Message); }
            catch (UnauthorizedAccessException) { throw new CardZipException("Windows won't let this program read that file."); }
            catch (ArgumentException) { throw new CardZipException(Damaged); }
            catch (OutOfMemoryException) { throw new CardZipException(TooBig); }
        }

        // The zip for reading, after the checks that need no more than its
        // end: .NET reads every name in a zip's directory into memory, so
        // the directory's size is held down first, on the same open file.
        public static ZipArchive OpenArchive(string path)
        {
            var file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
            try
            {
                CheckShape(file);
                file.Position = 0;
                return new ZipArchive(file, ZipArchiveMode.Read);
            }
            catch
            {
                file.Dispose();
                throw;
            }
        }

        static void CheckShape(FileStream file)
        {
            long length = file.Length;
            if (length > FileMax) throw new CardZipException(TooBig);
            if (length < 22) throw new CardZipException(NotAZip);
            var tail = new byte[(int)Math.Min(length, 22 + 65535)];
            file.Position = length - tail.Length;
            for (int got = 0, n; got < tail.Length; got += n)
                if ((n = file.Read(tail, got, tail.Length - got)) <= 0) throw new CardZipException(NotAZip);
            // The last end-of-directory record, the one .NET takes too.
            int at = tail.Length - 22;
            while (at >= 0 && !(tail[at] == 0x50 && tail[at + 1] == 0x4b && tail[at + 2] == 5 && tail[at + 3] == 6)) at--;
            if (at < 0) throw new CardZipException(NotAZip);
            int disk = BitConverter.ToUInt16(tail, at + 4), directoryDisk = BitConverter.ToUInt16(tail, at + 6);
            int here = BitConverter.ToUInt16(tail, at + 8), count = BitConverter.ToUInt16(tail, at + 10);
            long size = BitConverter.ToUInt32(tail, at + 12), offset = BitConverter.ToUInt32(tail, at + 16);
            // 0xFFFF and 0xFFFFFFFF send .NET to the zip64 records: no card
            // zip has them, and these bounds refuse them.
            if (disk != 0 || directoryDisk != 0 || here > EntryMax || count > EntryMax || size > DirectoryMax)
                throw new CardZipException(TooBig);
            if (offset + size != length - tail.Length + at) throw new CardZipException(NotAZip);
        }

        static Dictionary<string, ZipArchiveEntry> Entries(ZipArchive zip)
        {
            var entries = new Dictionary<string, ZipArchiveEntry>(StringComparer.Ordinal);
            // The card is FAT: names differing only in case (or in
            // trailing dots and spaces) are the same file there.
            var onCard = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            if (zip.Entries.Count > EntryMax) throw new CardZipException(TooBig);
            long total = 0;
            foreach (ZipArchiveEntry e in zip.Entries)
            {
                string name = e.FullName;
                if (name.EndsWith("/", StringComparison.Ordinal) && e.Length == 0) continue;   // a folder entry
                if (entries.ContainsKey(name) || !onCard.Add(name.TrimEnd('.', ' ')))
                    throw new CardZipException("This zip names \"" + name + "\" twice. Download the card files again.");
                // What it declares: enough to refuse, never to trust.
                if (e.Length < 0 || e.Length > ContentMax - total) throw new CardZipException(TooBig);
                total += e.Length;
                entries[name] = e;
            }
            return entries;
        }

        // Whether the card files are the ones the Domovoi on this PC built.
        // Only ThisServer may be written to a card. Unknown: it isn't
        // answering, so nothing can be checked. The public key is the one it
        // reports, never one out of the zip.
        public enum Origin { ThisServer, OtherServer, Unsigned, Altered, Unknown }

        public static Origin Check(CardPackage p, ServerKey server)
        {
            return Check(p, server, CancellationToken.None, null);
        }

        // The signature first: a zip this house didn't sign is never read
        // any further. Then everything in it is hashed, which takes a while
        // (progress: 0 to 100; cancel: OperationCanceledException).
        public static Origin Check(CardPackage p, ServerKey server, CancellationToken cancel, Action<int> progress)
        {
            p.EntryHashes.Clear();
            if (server == null) return Origin.Unknown;
            bool other = !string.IsNullOrEmpty(p.ServerFingerprint) && p.ServerFingerprint != server.Fingerprint;
            if (p.Manifest == null || p.Signature == null) return other ? Origin.OtherServer : Origin.Unsigned;
            byte[] context = Encoding.ASCII.GetBytes(SignContext);
            var message = new byte[context.Length + p.Manifest.Length];
            Buffer.BlockCopy(context, 0, message, 0, context.Length);
            Buffer.BlockCopy(p.Manifest, 0, message, context.Length, p.Manifest.Length);
            if (!server.Signed(message, p.Signature)) return other ? Origin.OtherServer : Origin.Altered;

            // The signed manifest names every file the zip holds, and no
            // other, and the files Open read are the ones it signed.
            Dictionary<string, object> listed = ManifestFiles(p.Manifest);
            var signed = new List<string>();
            foreach (string name in p.Names)
                if (name != Readme && name != ManifestJson && name != ManifestSig) signed.Add(name);
            if (listed == null || listed.Count != signed.Count) return Origin.Altered;
            foreach (string name in signed)
            {
                string read;
                if (Json.Str(listed, name) == null || (p.ReadHashes.TryGetValue(name, out read) && Json.Str(listed, name) != read)) return Origin.Altered;
            }

            Dictionary<string, string> hashes = Guarded(delegate { return HashSigned(p, listed, signed, cancel, progress); });
            if (hashes == null) return Origin.Altered;
            if (hashes["domovoi/payload.tar.gz"] != p.PayloadSha256)
                throw new CardZipException("The room software in this zip is damaged (its SHA-256 doesn't match). Download the card files again.");
            foreach (KeyValuePair<string, string> kv in hashes) p.EntryHashes[kv.Key] = kv.Value;
            return Origin.ThisServer;
        }

        static Dictionary<string, object> ManifestFiles(byte[] manifest)
        {
            Dictionary<string, object> doc;
            try { doc = Json.ParseObject(new UTF8Encoding(false, true).GetString(manifest)); }
            catch (FormatException) { return null; }
            catch (ArgumentException) { return null; }      // DecoderFallbackException too
            catch (InvalidOperationException) { return null; }
            return Json.Long(doc, "schema") == 1 ? Json.Obj(doc, "files") : null;
        }

        // Null when a file isn't the one the manifest signs.
        static Dictionary<string, string> HashSigned(CardPackage p, Dictionary<string, object> listed, List<string> signed, CancellationToken cancel, Action<int> progress)
        {
            using (ZipArchive zip = OpenArchive(p.ZipPath))
            {
                Dictionary<string, ZipArchiveEntry> entries = Entries(zip);
                if (!p.Names.SetEquals(entries.Keys)) return null;
                long all = 0, done = 0;
                foreach (string name in signed) all += entries[name].Length;
                all = Math.Max(1, all);
                int said = -1;
                Action<int> count = delegate (int n)
                {
                    done += n;
                    int percent = (int)Math.Min(100, done * 100 / all);
                    if (progress != null && percent != said) progress(said = percent);
                };
                var hashes = new Dictionary<string, string>(StringComparer.Ordinal);
                foreach (string name in signed)
                {
                    hashes[name] = HashEntry(entries[name], cancel, count);
                    if (hashes[name] != Json.Str(listed, name)) return null;
                }
                return hashes;
            }
        }

        static CardPackage OpenChecked(string path)
        {
            if (string.IsNullOrEmpty(path) || !File.Exists(path)) throw new CardZipException("There's no file there.");
            ZipArchive zip;
            try { zip = OpenArchive(path); }
            catch (InvalidDataException) { throw new CardZipException(NotAZip); }
            using (zip)
            {
                Dictionary<string, ZipArchiveEntry> entries = Entries(zip);
                foreach (string req in new[] { "domovoi/build-info.json", "domovoi/payload.sha256", "domovoi/payload.tar.gz", "domovoi/firstrun.sh", "domovoi/device-info.json", "config.txt", "cmdline.txt" })
                    if (!entries.ContainsKey(req))
                        throw new CardZipException("This isn't a Domovoi room card zip (it has no " + req + "). Download it from the dashboard: Settings > Rooms > prepare a room's SD card.");

                var pkg = new CardPackage();
                pkg.ZipPath = Path.GetFullPath(path);
                foreach (KeyValuePair<string, ZipArchiveEntry> kv in entries)
                {
                    pkg.Names.Add(kv.Key);
                    string dest = DestFor(kv.Key);
                    if (dest != null) pkg.Files.Add(new CardFile { Entry = kv.Key, Dest = dest, Size = kv.Value.Length });
                }
                Func<string, string, string> text = delegate (string name, string what) { return ReadText(entries[name], what, pkg.ReadHashes); };
                Func<string, string, Dictionary<string, object>> json = delegate (string name, string what) { return ReadJson(text(name, what), what); };

                Dictionary<string, object> info = json("domovoi/build-info.json", "build-info.json");
                if (Json.Long(info, "schema") != 1) throw new CardZipException("These card files come from a newer Domovoi than this card helper knows. Update Domovoi's tray icon (the release page has DomovoiTray.exe).");
                pkg.Board = Json.Str(info, "board") ?? "";
                string[] board;
                if (!Boards.TryGetValue(pkg.Board, out board))
                    throw new CardZipException("These card files are for a board this card helper doesn't know (\"" + pkg.Board + "\").");
                pkg.BoardLabel = board[0];
                pkg.BootMarker = board[1];
                pkg.MicProfile = Json.Str(info, "mic_profile") ?? "";
                pkg.BuiltAt = Json.Str(info, "built_at") ?? "";
                pkg.Offline = Json.Bool(info, "offline") ?? false;

                Dictionary<string, object> dev = json("domovoi/device-info.json", "device-info.json");
                pkg.SetupTransport = Json.Str(dev, "setup_transport") ?? "usb";
                if (pkg.SetupTransport != "usb" && pkg.SetupTransport != "portal")
                    throw new CardZipException("These card files ask for a setup route this card helper doesn't know (\"" + pkg.SetupTransport + "\").");
                if (pkg.IsPortal)
                {
                    pkg.ApSsid = Json.Str(dev, "ap_ssid");
                    if (pkg.ApSsid == null || !Ssid.IsMatch(pkg.ApSsid))
                        throw new CardZipException("These Wi-Fi setup card files don't name their setup network. Build them again in the dashboard.");
                }

                pkg.ConfigBlock = BootText.BlockFromZip(text("config.txt", "config.txt"));
                if (pkg.ConfigBlock == null) throw new CardZipException("This zip's config.txt isn't the one Domovoi writes. Download the card files again.");
                pkg.CmdlineTokens = BootText.TokensFromZip(text("cmdline.txt", "cmdline.txt"));
                if (pkg.CmdlineTokens == null) throw new CardZipException("This zip's cmdline.txt isn't the one Domovoi writes. Download the card files again.");

                Match m = Sha256Line.Match(text("domovoi/payload.sha256", "payload.sha256"));
                if (!m.Success) throw new CardZipException("This zip's payload.sha256 isn't the one Domovoi writes. Download the card files again.");
                pkg.PayloadSha256 = m.Groups[1].Value;
                if (entries.ContainsKey("domovoi/server-identity.json"))
                    pkg.ServerFingerprint = Json.Str(json("domovoi/server-identity.json", "server-identity.json"), "fingerprint");
                if (pkg.IsPortal && entries.ContainsKey(ClaimJson))
                    pkg.Claim = ReadClaim(json(ClaimJson, "claim.json"));
                ReadSignature(entries, pkg);
                return pkg;
            }
        }

        // The manifest and its signature. A zip without both keeps them null
        // (Check refuses it).
        static void ReadSignature(Dictionary<string, ZipArchiveEntry> entries, CardPackage pkg)
        {
            ZipArchiveEntry manifest, sig;
            if (!entries.TryGetValue(ManifestJson, out manifest) || !entries.TryGetValue(ManifestSig, out sig)) return;
            byte[] signature;
            try { signature = Convert.FromBase64String(ReadText(sig, "card-manifest.sig", null).Trim()); }
            catch (FormatException) { return; }
            pkg.Manifest = ReadBytes(manifest, "card-manifest.json");
            pkg.Signature = signature;
        }

        // An entry can inflate past the size it declares: read no further
        // than that.
        static string HashEntry(ZipArchiveEntry e, CancellationToken cancel, Action<int> count)
        {
            using (SHA256 h = SHA256.Create())
            using (Stream s = e.Open())
            {
                var buf = new byte[65536];
                long read = 0;
                int n;
                while ((n = s.Read(buf, 0, buf.Length)) > 0)
                {
                    cancel.ThrowIfCancellationRequested();
                    read += n;
                    if (read > e.Length) throw new CardZipException(Damaged);
                    h.TransformBlock(buf, 0, n, null, 0);
                    count(n);
                }
                h.TransformFinalBlock(buf, 0, 0);
                return Hex(h.Hash);
            }
        }

        // A pass that isn't the shape the server writes is left out (the
        // helper then asks for the password, as for an older zip) rather
        // than refusing card files that are otherwise fine.
        static CardClaim ReadClaim(Dictionary<string, object> d)
        {
            long? job = Json.Long(d, "job_id");
            string secret = Json.Str(d, "secret");
            if (Json.Long(d, "schema") != 1 || job == null || job <= 0 || secret == null || !ClaimSecret.IsMatch(secret)) return null;
            var c = new CardClaim { JobId = job.Value, Secret = secret };
            DateTimeOffset t;
            string exp = Json.Str(d, "expires_at");
            if (exp != null && DateTimeOffset.TryParse(exp, CultureInfo.InvariantCulture, DateTimeStyles.AssumeUniversal | DateTimeStyles.AdjustToUniversal, out t))
                c.ExpiresAt = t;
            return c;
        }

        const int TextMax = 1024 * 1024;

        // At most TextMax bytes, counted as they are read (an entry can
        // declare a smaller size than it inflates to).
        static string ReadText(ZipArchiveEntry e, string what, Dictionary<string, string> hashes)
        {
            byte[] b = ReadBytes(e, what);
            if (hashes != null) hashes[e.FullName] = Sha256Hex(b);
            try { return new UTF8Encoding(false, true).GetString(b); }
            catch (DecoderFallbackException) { throw new CardZipException("This zip's " + what + " isn't text."); }
        }

        static byte[] ReadBytes(ZipArchiveEntry e, string what)
        {
            if (e.Length > TextMax) throw new CardZipException("This zip's " + what + " is far too big to be Domovoi's.");
            using (Stream s = e.Open())
            using (var ms = new MemoryStream())
            {
                var buf = new byte[65536];
                int n;
                while ((n = s.Read(buf, 0, buf.Length)) > 0)
                {
                    if (ms.Length + n > TextMax) throw new CardZipException("This zip's " + what + " is far too big to be Domovoi's.");
                    ms.Write(buf, 0, n);
                }
                return ms.ToArray();
            }
        }

        static Dictionary<string, object> ReadJson(string text, string what)
        {
            try { return Json.ParseObject(text); }
            catch (FormatException) { throw new CardZipException("This zip's " + what + " isn't readable. Download the card files again."); }
            catch (ArgumentException) { throw new CardZipException("This zip's " + what + " isn't readable. Download the card files again."); }
            catch (InvalidOperationException) { throw new CardZipException("This zip's " + what + " isn't readable. Download the card files again."); }
        }

        public static string Sha256Hex(Stream s)
        {
            using (SHA256 h = SHA256.Create()) return Hex(h.ComputeHash(s));
        }

        static string Hex(byte[] d)
        {
            var sb = new StringBuilder(64);
            foreach (byte x in d) sb.Append(x.ToString("x2", CultureInfo.InvariantCulture));
            return sb.ToString();
        }

        public static string Sha256Hex(byte[] b)
        {
            using (var ms = new MemoryStream(b)) return Sha256Hex(ms);
        }
    }
}
