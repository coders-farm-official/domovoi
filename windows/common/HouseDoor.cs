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
// account runs it. So, on the connection the request is about to go on:
// this end must be listed and the other end must not be. Anything else,
// including a table that can't be read, and nothing is sent.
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
    }

    public static class HouseDoor
    {
        // Developer runs of the tray only (--web-url, --core-url: a
        // throwaway Domovoi that is itself a Windows program).
        public static volatile bool AllowWindowsPrograms;

        const int HeadMax = 16 * 1024;

        // Whether the connection from clientPort to serverPort ends inside
        // Linux: this end is listed, established, and no Windows program
        // holds the other. rows: Windows' TCP table.
        public static bool EndsInLinux(IEnumerable<TcpRow> rows, int clientPort, int serverPort)
        {
            bool ours = false;
            foreach (TcpRow r in rows)
            {
                if (r.LocalPort == serverPort && r.RemotePort == clientPort) return false;
                if (r.LocalPort == clientPort && r.RemotePort == serverPort && r.State == TcpRow.Established) ours = true;
            }
            return ours;
        }

        // Whether a Windows program listens on the port at all (Domovoi
        // never does). For things that only open a page or word a message.
        public static bool SomeoneElse(int port)
        {
            if (AllowWindowsPrograms) return false;
            try
            {
                foreach (Listener l in PortScan.Listeners())
                    if (l.Port == port) return true;
            }
            catch (Win32Exception) { }
            return false;
        }

        // Null when nothing answered. headers: name and value pairs.
        public static DoorReply Send(string method, string url, string json, IList<string> headers, int timeoutMs, int maxBytes)
        {
            NetGuard.Check(url);
            Uri u;
            if (!Uri.TryCreate(url, UriKind.Absolute, out u) || u.Scheme != Uri.UriSchemeHttp)
                return AllowWindowsPrograms ? null : new DoorReply { Refused = true };
            bool loopback = u.Host == "127.0.0.1" || string.Equals(u.Host, "localhost", StringComparison.OrdinalIgnoreCase);
            // Only this PC's IPv4 loopback can be judged by the table.
            if (!loopback && !AllowWindowsPrograms) return new DoorReply { Refused = true };
            var clock = Stopwatch.StartNew();
            try
            {
                using (var c = new TcpClient(AddressFamily.InterNetwork))
                {
                    IAsyncResult ar = c.BeginConnect(loopback ? "127.0.0.1" : u.Host, u.Port, null, null);
                    if (!ar.AsyncWaitHandle.WaitOne(timeoutMs)) return null;
                    c.EndConnect(ar);
                    if (!AllowWindowsPrograms && !Judge(((IPEndPoint)c.Client.LocalEndPoint).Port, u.Port))
                        return new DoorReply { Refused = true };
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

        static bool Judge(int clientPort, int serverPort)
        {
            try { return EndsInLinux(PortScan.Connections(), clientPort, serverPort); }
            catch (Win32Exception) { return false; }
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
