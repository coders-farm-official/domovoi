// Who is on the other end of Domovoi's ports, asked before anything is sent.
//
// The tray (and Setup's helper) talk to the dashboard on 6369 and the core
// on 6370 at this PC's loopback, and any program of any account on the PC
// can listen there while Domovoi isn't. The tray sends the dashboard the
// admin password, the admin session and a card's one-time pass, and acts on
// what both say (the key card zips are checked with, the console login
// written on a card, update requests). So a port that answers is no proof.
//
// Domovoi runs inside its own Linux system (WSL, mirrored networking), and
// a program in there does not appear in Windows' TCP table (PortScan.cs;
// the same holds for a connection: only this program's end of it is listed).
// A Windows program that accepted the connection does appear, whichever
// account runs it. So, on the connection the request is about to go on,
// there are three answers, and only the first sends anything:
//   * Linux: this end is listed and established, the other end isn't;
//   * a Windows program: the other end is listed with a process of its
//     own (refused, and said: DoorReply.Refused);
//   * can't tell: the connection closed or reset before the table was
//     read, or the table can't be read. A house restarting does that, so
//     it is "nothing answered" (after one more try), never "another
//     program".
//
// Not told apart from Domovoi by this: a program inside another Linux
// system on this PC (another WSL distribution, which any account can set
// up, not only an administrator) holding the port while Domovoi is down.
//
// HTTP is spoken here, over the one socket that was checked: HttpWebRequest
// picks its own connection, after the headers would already be decided.

using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Text;

namespace Domovoi.Windows
{
    public sealed class DoorReply
    {
        public int Status;
        public string Body = "";
        // Something answered, and it isn't Domovoi (or that couldn't be
        // told): nothing was sent to it, and there is no status.
        public bool Refused;
        public int HolderPid;       // Refused: the program that answered
    }

    public enum DoorEnd { Linux, WindowsProgram, CantTell }

    public static class HouseDoor
    {
        // Developer runs of the tray (--web-url and friends) may talk to a
        // throwaway Domovoi that is itself a Windows program. Never on the
        // installed house's ports, however its address is spelled.
        public static volatile bool Developer;
        public const int DashboardPort = 6369, CorePort = 6370;

        public static bool Exempt(int port)
        {
            return Developer && port != DashboardPort && port != CorePort;
        }

        // Where a refusal is written down (the tray's log).
        public static Action<string> Log;
        static readonly Dictionary<int, int> said = new Dictionary<int, int>();   // port: PID

        // Windows' table (the tests answer for it).
        public static Func<List<TcpRow>> Table = PortScan.Connections;

        const int HeadMax = 16 * 1024;

        // What holds the other end of the connection from clientPort to
        // serverPort. rows: Windows' TCP table; pid: the Windows program's.
        public static DoorEnd Look(IEnumerable<TcpRow> rows, int clientPort, int serverPort, out int pid)
        {
            pid = 0;
            bool ours = false, other = false;
            foreach (TcpRow r in rows)
            {
                if (r.LocalPort == serverPort && r.RemotePort == clientPort)
                {
                    if (r.Pid > 0 && r.State != TcpRow.TimeWait) { pid = r.Pid; return DoorEnd.WindowsProgram; }
                    other = true;       // listed, but nobody's: can't tell
                }
                if (r.LocalPort == clientPort && r.RemotePort == serverPort && r.State == TcpRow.Established) ours = true;
            }
            return ours && !other ? DoorEnd.Linux : DoorEnd.CantTell;
        }

        // Whether a Windows program listens on the port at all (Domovoi
        // never does). For things that only open a page or word a message.
        public static bool SomeoneElse(int port)
        {
            if (Exempt(port)) return false;
            try
            {
                foreach (Listener l in PortScan.Listeners())
                    if (l.Port == port) return true;
            }
            catch (Win32Exception) { }
            return false;
        }

        // Null when nothing answered (or it couldn't be told who did: then
        // nothing was sent either). headers: name and value pairs.
        public static DoorReply Send(string method, string url, string json, IList<string> headers, int timeoutMs, int maxBytes)
        {
            NetGuard.Check(url);
            Uri u;
            if (!Uri.TryCreate(url, UriKind.Absolute, out u)) return null;
            bool loopback = u.Host == "127.0.0.1" || string.Equals(u.Host, "localhost", StringComparison.OrdinalIgnoreCase);
            // Only this PC's IPv4 loopback, over plain HTTP, can be judged
            // by the table.
            if ((!loopback || u.Scheme != Uri.UriSchemeHttp) && !Exempt(u.Port)) return new DoorReply { Refused = true };
            var clock = Stopwatch.StartNew();
            bool cantTell;
            DoorReply reply = Once(method, u, loopback, json, headers, clock, timeoutMs, maxBytes, out cantTell);
            // A connection that closed under the look: once more.
            if (cantTell) reply = Once(method, u, loopback, json, headers, clock, timeoutMs, maxBytes, out cantTell);
            return reply;
        }

        static DoorReply Once(string method, Uri u, bool loopback, string json, IList<string> headers, Stopwatch clock, int timeoutMs, int maxBytes, out bool cantTell)
        {
            cantTell = false;
            try
            {
                using (var c = new TcpClient(AddressFamily.InterNetwork))
                {
                    IAsyncResult ar = c.BeginConnect(loopback ? "127.0.0.1" : u.Host, u.Port, null, null);
                    if (!ar.AsyncWaitHandle.WaitOne(Left(clock, timeoutMs))) return null;
                    c.EndConnect(ar);
                    if (!Exempt(u.Port))
                    {
                        int pid;
                        DoorEnd peer = Judge(((IPEndPoint)c.Client.LocalEndPoint).Port, u.Port, out pid);
                        if (peer == DoorEnd.CantTell) { cantTell = true; return null; }
                        if (peer == DoorEnd.WindowsProgram)
                        {
                            Say(u.Port, pid);
                            return new DoorReply { Refused = true, HolderPid = pid };
                        }
                    }
                    c.SendTimeout = Left(clock, timeoutMs);
                    NetworkStream s = c.GetStream();
                    byte[] body = json == null ? null : new UTF8Encoding(false).GetBytes(json);
                    var head = new StringBuilder();
                    head.Append(method).Append(' ').Append(u.PathAndQuery).Append(" HTTP/1.1\r\n");
                    head.Append("Host: ").Append(u.Authority).Append("\r\n");
                    head.Append("Accept: application/json\r\nUser-Agent: DomovoiTray\r\nConnection: close\r\n");
                    for (int i = 0; headers != null && i + 1 < headers.Count; i += 2)
                    {
                        if (headers[i + 1].IndexOfAny(new[] { '\r', '\n' }) >= 0) return null;
                        head.Append(headers[i]).Append(": ").Append(headers[i + 1]).Append("\r\n");
                    }
                    if (body != null)
                        head.Append("Content-Type: application/json\r\nContent-Length: ").Append(body.Length.ToString(CultureInfo.InvariantCulture)).Append("\r\n");
                    head.Append("\r\n");
                    byte[] h = Encoding.ASCII.GetBytes(head.ToString());
                    s.Write(h, 0, h.Length);
                    if (body != null) s.Write(body, 0, body.Length);
                    return Read(c, s, clock, timeoutMs, maxBytes);
                }
            }
            catch (SocketException) { return null; }
            catch (IOException) { return null; }
            catch (ObjectDisposedException) { return null; }
        }

        static DoorEnd Judge(int clientPort, int serverPort, out int pid)
        {
            pid = 0;
            try { return Look(Table(), clientPort, serverPort, out pid); }
            catch (Win32Exception) { return DoorEnd.CantTell; }
        }

        // Once per program and port, not once every five seconds.
        static void Say(int port, int pid)
        {
            lock (said)
            {
                int last;
                if (Log == null || (said.TryGetValue(port, out last) && last == pid)) return;
                said[port] = pid;
            }
            string line = "port " + port.ToString(CultureInfo.InvariantCulture) + " is answered by a Windows program, so nothing was sent to it: PID "
                + pid.ToString(CultureInfo.InvariantCulture) + ", " + (ImageOf(pid) ?? "(its file can't be read)");
            Log(line);
        }

        [DllImport("kernel32.dll", SetLastError = true)]
        static extern IntPtr OpenProcess(uint access, bool inherit, int pid);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool QueryFullProcessImageName(IntPtr process, uint flags, StringBuilder name, ref int size);

        [DllImport("kernel32.dll")]
        static extern bool CloseHandle(IntPtr handle);

        // A process's program file, also for another account's, or null.
        public static string ImageOf(int pid)
        {
            IntPtr p = OpenProcess(0x1000 /* PROCESS_QUERY_LIMITED_INFORMATION */, false, pid);
            if (p == IntPtr.Zero) return null;
            try
            {
                var name = new StringBuilder(1024);
                int size = name.Capacity;
                return QueryFullProcessImageName(p, 0, name, ref size) ? name.ToString() : null;
            }
            finally { CloseHandle(p); }
        }

        static int Left(Stopwatch clock, int timeoutMs)
        {
            long left = timeoutMs - clock.ElapsedMilliseconds;
            if (left <= 0) throw new IOException("out of time");
            return (int)left;
        }

        static int Some(TcpClient c, NetworkStream s, byte[] buf, Stopwatch clock, int timeoutMs)
        {
            c.ReceiveTimeout = Left(clock, timeoutMs);
            return s.Read(buf, 0, buf.Length);
        }

        static DoorReply Read(TcpClient c, NetworkStream s, Stopwatch clock, int timeoutMs, int maxBytes)
        {
            var got = new MemoryStream();
            var buf = new byte[8192];
            int headEnd = -1, n;
            while (headEnd < 0)
            {
                if ((n = Some(c, s, buf, clock, timeoutMs)) <= 0 || got.Length > HeadMax) return null;
                got.Write(buf, 0, n);
                headEnd = HeadEnd(got.GetBuffer(), (int)got.Length);
            }
            string[] lines = Encoding.ASCII.GetString(got.GetBuffer(), 0, headEnd).Split(new[] { "\r\n" }, StringSplitOptions.None);
            string[] first = lines[0].Split(' ');
            var reply = new DoorReply();
            if (first.Length < 2 || !first[0].StartsWith("HTTP/1.", StringComparison.Ordinal)
                || !int.TryParse(first[1], NumberStyles.None, CultureInfo.InvariantCulture, out reply.Status)) return null;
            long length = -1;
            bool chunked = false;
            foreach (string line in lines)
            {
                int i = line.IndexOf(':');
                if (i < 0) continue;
                string k = line.Substring(0, i).Trim().ToLowerInvariant(), v = line.Substring(i + 1).Trim();
                if (k == "content-length" && !long.TryParse(v, NumberStyles.None, CultureInfo.InvariantCulture, out length)) return null;
                if (k == "transfer-encoding") chunked = v.ToLowerInvariant().Contains("chunked");
            }
            var rest = new MemoryStream();
            rest.Write(got.GetBuffer(), headEnd + 4, (int)got.Length - headEnd - 4);
            // Never more than maxBytes (and the chunk framing around it).
            long stop = chunked || length < 0 ? maxBytes : Math.Min(length, maxBytes);
            while (rest.Length < stop && (n = Some(c, s, buf, clock, timeoutMs)) > 0) rest.Write(buf, 0, n);
            byte[] body = rest.ToArray();
            if (chunked) body = Unchunk(body);
            else if (length >= 0 && body.Length < Math.Min(length, maxBytes)) return null;
            reply.Body = Encoding.UTF8.GetString(body, 0, Math.Min(body.Length, maxBytes));
            return reply;
        }

        static int HeadEnd(byte[] b, int length)
        {
            for (int i = 0; i + 3 < length; i++)
                if (b[i] == '\r' && b[i + 1] == '\n' && b[i + 2] == '\r' && b[i + 3] == '\n') return i;
            return -1;
        }

        static byte[] Unchunk(byte[] b)
        {
            var o = new MemoryStream();
            int at = 0;
            while (at < b.Length)
            {
                int eol = at;
                while (eol + 1 < b.Length && !(b[eol] == '\r' && b[eol + 1] == '\n')) eol++;
                int size;
                if (!int.TryParse(Encoding.ASCII.GetString(b, at, eol - at).Split(';')[0].Trim(), NumberStyles.AllowHexSpecifier, CultureInfo.InvariantCulture, out size)
                    || size <= 0) break;
                at = eol + 2;
                int take = Math.Min(size, b.Length - at);
                if (take <= 0) break;
                o.Write(b, at, take);
                at += take + 2;
            }
            return o.ToArray();
        }
    }
}
