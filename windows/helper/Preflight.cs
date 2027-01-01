// Preflight (PLAN 4.1): read-only checks before Setup changes anything.
// Prints key=value lines for Setup's pages; "fatal=" lines stop Setup,
// "warn=" lines are shown, "port_owner=" lines become one pop-up each.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Management;
using System.Net;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Threading;
using Microsoft.Win32;

namespace Domovoi.Windows.Helper
{
    static class Preflight
    {
        public const int MinBuild = 22621;
        public const int MinRamGb = 16;
        public const int MinFreeGb = 40;
        // The WSL package Setup was tested against, and builds known bad
        // (PLAN 4.4: 2.9.3 pre-release, a mirrored-mode port-bind regression,
        // microsoft/WSL#40984).
        public static readonly Version MinWsl = new Version(2, 7, 14);
        public static readonly string[] DeniedWsl = { "2.9.3" };

        // PLAN 4.1 "Internet now": every host the install downloads from,
        // on the Windows side and inside provision.sh.
        public static readonly string[] InternetHosts =
        {
            "github.com", "raw.githubusercontent.com", "releases.ubuntu.com", "archive.ubuntu.com",
            "security.ubuntu.com", "download.docker.com", "registry-1.docker.io", "pypi.org",
            "files.pythonhosted.org", "huggingface.co", "registry.ollama.ai",
        };

        // The pinned Ubuntu image's only source. An update over an install
        // that already holds the image (Setup passes --have-image) needs
        // nothing from it, so it isn't checked: 2026-10-30 an update stopped
        // because this one host was down while the house had the image.
        public const string UbuntuImageHost = "releases.ubuntu.com";

        public static void Run(Output o, bool portsOnly, bool skipInternet, bool installing, bool haveImage)
        {
            Ports(o, installing);
            if (portsOnly) return;
            EarlierUninstall(o);
            LeftoverProfile(o);
            Os(o);
            SmartAppControl(o);
            Memory(o);
            Virtualization(o);
            Disk(o);
            WslState(o);
            Network(o);
            // From an offline kit the internet isn't checked: Setup passes
            // --skip-internet with --offline, and anything else is a fault.
            if (!skipInternet && NetGuard.Offline) throw new InvalidOperationException("the internet check" + NetGuard.Fault);
            if (!skipInternet) Internet(o, haveImage);
        }

        // -- ports ------------------------------------------------------

        public static List<PortRange> ExcludedRanges()
        {
            try
            {
                var psi = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "netsh.exe"), "int ipv4 show excludedportrange protocol=tcp");
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.RedirectStandardOutput = true;
                using (var p = Process.Start(psi))
                {
                    string text = p.StandardOutput.ReadToEnd();
                    p.WaitForExit(15000);
                    return PortCheck.ParseExcludedRanges(text);
                }
            }
            catch (System.ComponentModel.Win32Exception) { return new List<PortRange>(); }
        }

        // installing: Setup's check again while DomovoiHost sets Domovoi up
        // (right before it starts, or after a step failed). Then the host
        // runs, but Domovoi's own Linux services never show in Windows'
        // table (PortScan), so whatever holds a port is another program; and
        // Windows' excluded ranges are left out, because the WSL VM starting
        // may itself reserve ranges and they can't be told apart from here.
        public static void Ports(Output o, bool installing)
        {
            if (!installing)
            {
                // Setup run again over a running install (a repair): the ports
                // are Domovoi's own. Setup stops DomovoiHost before it installs.
                using (var s = HostService.Find())
                {
                    if (s != null && s.Status != System.ServiceProcess.ServiceControllerStatus.Stopped)
                    {
                        o.Kv("ports_taken", "0");
                        o.Kv("ports_note", "Domovoi is already running here; its own ports were not checked");
                        return;
                    }
                }
            }
            var listeners = PortScan.Listeners();
            var owners = PortCheck.Owners(listeners, installing ? null : ExcludedRanges());
            o.Kv("ports_taken", owners.Count > 0 ? "1" : "0");
            foreach (var w in owners) o.Kv("port_owner", w.Kind + "|" + w.Title + "|" + w.Advice);
            ShortAddress(o, listeners);
        }

        // The short address's port 80 (Ports.cs, ShortAddressCheck): for the
        // log only, never a pop-up. Taken, the dashboard leaves it alone and
        // says so in Settings.
        static void ShortAddress(Output o, List<Listener> listeners)
        {
            o.Kv("short_address", ShortAddressCheck.State(listeners));
            var reserved = ShortAddressCheck.ParseUrlAcl(UrlAcl());
            if (reserved.Count > 0) o.Kv("short_address_urlacl", string.Join(" ", reserved.ToArray()));
        }

        // `netsh http show urlacl`: a read. Never `add` or `delete` here.
        static string UrlAcl()
        {
            try
            {
                var psi = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "netsh.exe"), "http show urlacl");
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.RedirectStandardOutput = true;
                using (var p = Process.Start(psi))
                {
                    string text = p.StandardOutput.ReadToEnd();
                    p.WaitForExit(15000);
                    return text;
                }
            }
            catch (System.ComponentModel.Win32Exception) { return ""; }
            catch (InvalidOperationException) { return ""; }
        }

        // -- an uninstall Windows finishes at the next restart -----------

        // An earlier uninstall may have left files for Windows to delete at
        // the next restart (still open then) and the account's profile for a
        // startup task. Those deletes go by path: a new install before that
        // restart would lose its own files at it. So Setup asks for the
        // restart first (the review of 2026-10-12).
        static void EarlierUninstall(Output o)
        {
            var entries = new List<string>();
            using (var hklm = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, RegistryView.Registry64))
            using (var k = hklm.OpenSubKey(PendingDeletes.Key))
            {
                if (k != null)
                    foreach (string v in PendingDeletes.Values)
                    {
                        var list = k.GetValue(v) as string[];
                        if (list != null) entries.AddRange(list);
                    }
            }
            string programFiles = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "Domovoi");
            int n = PendingDeletes.Under(entries, new[] { Paths.ProgramData, programFiles });
            bool task = ProfileTaskPending();
            o.Kv("pending_restart", n > 0 || task ? "1" : "0");
            if (n > 0 || task)
                o.Kv("fatal", "An earlier Domovoi is still being removed: Windows finishes that at the next restart ("
                    + (n > 0 ? Inv.S(n) + " file(s) in " + Paths.ProgramData + " or " + programFiles : "")
                    + (n > 0 && task ? ", and " : "") + (task ? "its old account's profile" : "")
                    + "). Restart Windows, then run Setup again."
                    + (task ? " If you have just restarted, wait five minutes and check again." : ""));
        }

        // A domovoi-svc profile folder whose account is gone (LeftoverProfiles).
        static void LeftoverProfile(Output o)
        {
            var entries = new List<ProfileEntry>();
            string profiles = null;
            using (var hklm = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, RegistryView.Registry64))
            using (var k = hklm.OpenSubKey(Account.ProfileListKey))
            {
                if (k != null)
                {
                    profiles = Environment.ExpandEnvironmentVariables(k.GetValue("ProfilesDirectory") as string ?? "");
                    foreach (string sid in k.GetSubKeyNames())
                        using (var p = k.OpenSubKey(sid))
                        {
                            string img = p == null ? null : p.GetValue("ProfileImagePath") as string;
                            if (!string.IsNullOrEmpty(img)) entries.Add(new ProfileEntry(sid, Environment.ExpandEnvironmentVariables(img)));
                        }
                }
            }
            var folders = new List<string>();
            if (!string.IsNullOrEmpty(profiles) && Directory.Exists(profiles))
                folders.AddRange(Directory.GetDirectories(profiles, Paths.AccountName + "*"));
            var found = LeftoverProfiles.Find(entries, folders, SidIsAnAccount);
            o.Kv("leftover_profile", found.Count > 0 ? found[0].Path : "");
            if (found.Count > 0) o.Kv("fatal", LeftoverProfiles.Message(found));
        }

        // False only when Windows says the SID maps to no account.
        public static bool SidIsAnAccount(string sid)
        {
            try
            {
                new System.Security.Principal.SecurityIdentifier(sid).Translate(typeof(System.Security.Principal.NTAccount));
                return true;
            }
            catch (System.Security.Principal.IdentityNotMappedException) { return false; }
            catch (SystemException) { return true; }
        }

        // The uninstall's one-time startup task (ProfileTask) is registered
        // and has not had its restart yet.
        static bool ProfileTaskPending()
        {
            using (var hklm = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, RegistryView.Registry64))
            using (var k = hklm.OpenSubKey(@"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Schedule\TaskCache\Tree\" + ProfileTask.TaskName))
                if (k == null) return false;
            DateTime? registered = null;
            try
            {
                string file = Path.Combine(Environment.SystemDirectory, "Tasks", ProfileTask.TaskName);
                if (File.Exists(file)) registered = File.GetLastWriteTimeUtc(file);
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
            return ProfileTaskDue(registered, DateTime.UtcNow, TimeSpan.FromMilliseconds(Native.GetTickCount64()));
        }

        // A task still registered well after a restart that came after it was
        // made did not finish (a damaged WMI, an earlier release's script):
        // "restart Windows" would not help, so Setup goes on, and the profile,
        // if it is still there, is LeftoverProfile's to name. The task only
        // ever deletes the removed account's own profile (by its SID), never
        // a new install's. When the time can't be read: still due.
        public static bool ProfileTaskDue(DateTime? registeredUtc, DateTime nowUtc, TimeSpan sinceBoot)
        {
            if (registeredUtc == null || sinceBoot < TimeSpan.FromMinutes(5)) return true;
            return registeredUtc.Value > nowUtc - sinceBoot;
        }

        // -- the machine ------------------------------------------------

        static void Os(Output o)
        {
            int build = Environment.OSVersion.Version.Build;
            string edition = "", product = "";
            using (var hklm = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, RegistryView.Registry64))
            using (var k = hklm.OpenSubKey(@"SOFTWARE\Microsoft\Windows NT\CurrentVersion"))
            {
                if (k != null)
                {
                    edition = k.GetValue("EditionID") as string ?? "";
                    product = k.GetValue("ProductName") as string ?? "";
                }
            }
            string arch = Environment.GetEnvironmentVariable("PROCESSOR_ARCHITECTURE", EnvironmentVariableTarget.Machine) ?? "";
            o.Kv("os_build", Inv.S(build));
            o.Kv("os_edition", edition);
            o.Kv("os_arch", arch);
            if (build < MinBuild) o.Kv("fatal", "Domovoi needs Windows 11 version 22H2 or later (build " + Inv.S(MinBuild) + "); this PC has build " + Inv.S(build) + ".");
            if (!string.Equals(arch, "AMD64", StringComparison.OrdinalIgnoreCase)) o.Kv("fatal", "Domovoi needs a 64-bit Intel or AMD PC (x64); this PC is " + arch + ".");
            bool avx2 = Native.IsProcessorFeaturePresent(Native.PF_AVX2_INSTRUCTIONS_AVAILABLE);
            o.Kv("avx2", avx2 ? "1" : "0");
            if (!avx2) o.Kv("warn", "This processor has no AVX2; speech recognition and the AI models will run slower.");
        }

        // Smart App Control (Windows 11) blocks programs that have no
        // signature and no reputation. This build is unsigned (code
        // signing is on hold, PLAN 10), so with it on, Windows blocks
        // DomovoiSetupHelper.exe and DomovoiHost.exe, and Setup itself. The
        // state is VerifiedAndReputablePolicyState: 0 off, 1 on, 2 evaluation
        // (Windows watches, blocks nothing yet, and may turn it on later).
        public static string SmartAppControlState()
        {
            using (var hklm = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, RegistryView.Registry64))
            using (var k = hklm.OpenSubKey(@"SYSTEM\CurrentControlSet\Control\CI\Policy"))
            {
                object v = k == null ? null : k.GetValue("VerifiedAndReputablePolicyState");
                if (!(v is int)) return "unknown";
                switch ((int)v)
                {
                    case 0: return "off";
                    case 1: return "on";
                    case 2: return "evaluation";
                    default: return "unknown";
                }
            }
        }

        public const string SmartAppControlHelp = "Turn it off in Windows Security > App & browser control > Smart App Control settings. On many Windows 11 builds it can only be turned back on by resetting or reinstalling Windows, so read what Windows Security says first (docs/WINDOWS_HOST.md, \"Unsigned\").";

        static void SmartAppControl(Output o)
        {
            string s = SmartAppControlState();
            o.Kv("smart_app_control", s);
            if (s == "on")
                o.Kv("fatal", "Smart App Control is on. It blocks programs without a signature, and this version of Domovoi is not code-signed yet: Windows would block Setup's helper now and the Domovoi service at every start. " + SmartAppControlHelp);
            else if (s == "evaluation")
                o.Kv("warn", "Smart App Control is in evaluation mode. If Windows turns it on later, it blocks Domovoi's unsigned service, and Domovoi stops starting. " + SmartAppControlHelp);
        }

        public static long InstalledRamBytes()
        {
            ulong kb;
            if (Native.GetPhysicallyInstalledSystemMemory(out kb)) return (long)kb * 1024;
            using (var s = new ManagementObjectSearcher("SELECT TotalPhysicalMemory FROM Win32_ComputerSystem"))
                foreach (ManagementObject m in s.Get()) using (m) return Convert.ToInt64(m["TotalPhysicalMemory"]);
            return 0;
        }

        static void Memory(Output o)
        {
            long bytes = InstalledRamBytes();
            int gb = (int)Math.Round(bytes / (1024.0 * 1024 * 1024));
            o.Kv("ram_gb", Inv.S(gb));
            o.Kv("wsl_memory_gb", Inv.S(WslConfig.MemoryCapGb(bytes)));
            // What the AI models download on this PC, for Setup's AI page.
            o.Kv("ai_models_gb", AiModels.DownloadGb(WslConfig.MemoryCapGb(bytes)));
            // Setup's memory page (MemoryShare.cs): the slider's range, and
            // the household's own choice on a re-run (DomovoiHost keeps it
            // in host-state.json, as the dashboard's), which the page starts at.
            LimitsBounds b = MemoryShare.Bounds(bytes, HardwareLimits.UsableRamBytes());
            o.Kv("wsl_memory_min_gb", Inv.S(b.MemoryMin));
            o.Kv("wsl_memory_max_gb", Inv.S(b.MemoryMax));
            int? chosen = ChosenMemoryGb();
            o.Kv("wsl_memory_chosen_gb", chosen.HasValue ? Inv.S(MemoryShare.Clamp(chosen.Value, b)) : "");
            if (gb < MinRamGb) o.Kv("fatal", "Domovoi needs at least " + Inv.S(MinRamGb) + " GB of memory; this PC has " + Inv.S(gb) + " GB.");
        }

        // The household's memory choice DomovoiHost keeps, or null (none,
        // or no install to read it from).
        static int? ChosenMemoryGb()
        {
            try
            {
                var st = Steps.ReadHostFile(Path.Combine(Paths.HostOut, "host-state.json"));
                return LimitsChoice.FromJson(Json.Obj(st, "limits")).MemoryGb;
            }
            catch (IOException) { return null; }
            catch (UnauthorizedAccessException) { return null; }
            catch (FormatException) { return null; }
            catch (InvalidOperationException) { return null; }
        }

        static void Virtualization(Output o)
        {
            bool? hyper = null, firmware = null;
            // Each question on its own: a damaged WMI repository can fail one
            // class ("Invalid class" for Win32_Processor) and answer the other.
            try
            {
                using (var s = new ManagementObjectSearcher("SELECT HypervisorPresent FROM Win32_ComputerSystem"))
                    foreach (ManagementObject m in s.Get()) using (m) hyper = (bool?)m["HypervisorPresent"];
            }
            catch (ManagementException) { }
            catch (COMException) { }
            try
            {
                using (var s = new ManagementObjectSearcher("SELECT VirtualizationFirmwareEnabled FROM Win32_Processor"))
                    foreach (ManagementObject m in s.Get()) using (m) { firmware = (bool?)m["VirtualizationFirmwareEnabled"]; break; }
            }
            catch (ManagementException) { }
            catch (COMException) { }
            // Asked only when WMI says nothing about the firmware; no WMI in it.
            bool feature = firmware == null && Native.IsProcessorFeaturePresent(Native.PF_VIRT_FIRMWARE_ENABLED);
            string v = VirtualizationState(hyper, firmware, feature);
            o.Kv("virtualization", v);
            if (v == "off") o.Kv("fatal", "Virtualization is turned off in this PC's firmware (BIOS/UEFI). Turn on Intel VT-x or AMD-V (often called \"SVM\" or \"Virtualization Technology\"), then run Setup again (docs/WINDOWS_HOST.md, \"Turning virtualization on\").");
            if (v == "unknown") o.Kv("warn", "Setup could not tell whether virtualization is on. Check Task Manager > Performance > CPU: if it says Virtualization: Disabled, turn it on in the firmware first (docs/WINDOWS_HOST.md, \"Turning virtualization on\").");
        }

        // ok, off or unknown. The firmware answers read false once a
        // hypervisor runs (PLAN 4.1), so a running hypervisor is enough, and
        // "off" (which stops Setup) needs WMI to say none is running.
        public static string VirtualizationState(bool? hypervisor, bool? firmware, bool featurePresent)
        {
            if (hypervisor == true || firmware == true || featurePresent) return "ok";
            return hypervisor == false ? "off" : "unknown";
        }

        static void Disk(Output o)
        {
            string sys = Path.GetPathRoot(Environment.SystemDirectory);
            var d = new DriveInfo(sys);
            long freeGb = d.AvailableFreeSpace / (1024L * 1024 * 1024);
            o.Kv("disk_free_gb", Inv.S(freeGb));
            if (freeGb < MinFreeGb) o.Kv("fatal", "Domovoi needs at least " + Inv.S(MinFreeGb) + " GB free on " + sys + "; there are " + Inv.S(freeGb) + " GB.");
            string media = "unknown";
            try
            {
                using (var s = new ManagementObjectSearcher(@"root\Microsoft\Windows\Storage", "SELECT DiskNumber FROM MSFT_Partition WHERE DriveLetter = '" + sys.Substring(0, 1) + "'"))
                {
                    foreach (ManagementObject p in s.Get())
                    {
                        using (p)
                        {
                            string n = Convert.ToString(p["DiskNumber"]);
                            using (var q = new ManagementObjectSearcher(@"root\Microsoft\Windows\Storage", "SELECT MediaType FROM MSFT_PhysicalDisk WHERE DeviceId = '" + n + "'"))
                                foreach (ManagementObject pd in q.Get())
                                    using (pd)
                                    {
                                        int t = Convert.ToInt32(pd["MediaType"]);
                                        media = t == 3 ? "hdd" : (t == 4 ? "ssd" : (t == 5 ? "scm" : "unknown"));
                                    }
                        }
                    }
                }
            }
            catch (ManagementException) { }
            catch (COMException) { }
            o.Kv("disk_media", media);
            if (media == "hdd") o.Kv("warn", "Windows is on a spinning hard disk; Domovoi works, but an SSD makes it much faster.");
        }

        public static string WslVersion()
        {
            if (!File.Exists(Paths.WslExe)) return null;
            var v = FileVersionInfo.GetVersionInfo(Paths.WslExe);
            return Inv.F("{0}.{1}.{2}", v.FileMajorPart, v.FileMinorPart, v.FileBuildPart);
        }

        // ok, missing, old or denied (PLAN 4.4).
        public static string WslStatus(string version)
        {
            if (version == null) return "missing";
            if (DeniedWsl.Contains(version)) return "denied";
            return new Version(version) < MinWsl ? "old" : "ok";
        }

        public static bool VmpEnabled()
        {
            using (var s = new ManagementObjectSearcher("SELECT InstallState FROM Win32_OptionalFeature WHERE Name = 'VirtualMachinePlatform'"))
                foreach (ManagementObject m in s.Get()) using (m) return Convert.ToInt32(m["InstallState"]) == 1;
            return false;
        }

        // enabled, disabled, or unknown when Windows' WMI can't say (Setup then
        // runs dism, which changes nothing if the feature is on already).
        public static string VmpState() { return VmpStateFrom(VmpEnabled); }

        public static string VmpStateFrom(Func<bool> query)
        {
            try { return query() ? "enabled" : "disabled"; }
            catch (ManagementException) { }
            catch (COMException) { }
            catch (UnauthorizedAccessException) { }
            return "unknown";
        }

        static void WslState(Output o)
        {
            string v = WslVersion();
            o.Kv("wsl_version", v ?? "");
            o.Kv("wsl", WslStatus(v));
            string vmp = VmpState();
            o.Kv("vmp", vmp);
            if (vmp == "unknown") o.Kv("warn", "Setup could not check whether the Windows feature Virtual Machine Platform is on; it makes sure it is on before it installs.");
        }

        // -- the network ------------------------------------------------

        public sealed class LanInfo
        {
            public string Ip;
            public int Prefix;
            public string Subnet;
            public string Mac;
            public string Alias;
            public int IfIndex;
            public bool Private;
            public string Category;
        }

        public static LanInfo Lan()
        {
            uint idx;
            // The interface Windows would use for the internet (1.1.1.1).
            if (Native.GetBestInterface(0x01010101, out idx) != 0) return null;
            foreach (var nic in NetworkInterface.GetAllNetworkInterfaces())
            {
                IPInterfaceProperties props = nic.GetIPProperties();
                IPv4InterfaceProperties v4;
                try { v4 = props.GetIPv4Properties(); }
                catch (NetworkInformationException) { continue; }
                if (v4 == null || v4.Index != (int)idx) continue;
                foreach (var ua in props.UnicastAddresses)
                {
                    if (ua.Address.AddressFamily != AddressFamily.InterNetwork) continue;
                    var info = new LanInfo();
                    info.Ip = ua.Address.ToString();
                    info.Prefix = global::Domovoi.Windows.Lan.PrefixFromMask(ua.IPv4Mask.ToString());
                    info.Subnet = global::Domovoi.Windows.Lan.Subnet(info.Ip, info.Prefix < 8 ? 8 : info.Prefix);
                    info.Mac = string.Join("-", nic.GetPhysicalAddress().GetAddressBytes().Select(b => b.ToString("X2")).ToArray());
                    info.Alias = nic.Name;
                    info.IfIndex = (int)idx;
                    info.Private = global::Domovoi.Windows.Lan.IsPrivateIPv4(info.Ip) && info.Prefix >= 8;
                    info.Category = Category((int)idx);
                    return info;
                }
            }
            return null;
        }

        static string Category(int ifIndex)
        {
            try
            {
                using (var s = new ManagementObjectSearcher(@"root\StandardCimv2", "SELECT NetworkCategory FROM MSFT_NetConnectionProfile WHERE InterfaceIndex = " + Inv.S(ifIndex)))
                    foreach (ManagementObject m in s.Get())
                        using (m)
                        {
                            int c = Convert.ToInt32(m["NetworkCategory"]);
                            return c == 0 ? "Public" : (c == 1 ? "Private" : (c == 2 ? "Domain" : "unknown"));
                        }
            }
            catch (ManagementException) { }
            catch (COMException) { }
            return "unknown";
        }

        static void Network(Output o)
        {
            LanInfo l = Lan();
            if (l == null)
            {
                o.Kv("lan", "none");
                o.Kv("warn", "This PC has no network connection Setup could find; phones and satellites will not reach Domovoi until it has one.");
                return;
            }
            o.Kv("lan_ip", l.Ip);
            o.Kv("lan_prefix", Inv.S(l.Prefix));
            o.Kv("lan_subnet", l.Subnet);
            o.Kv("lan_mac", l.Mac);
            o.Kv("lan_interface", l.Alias);
            o.Kv("lan_category", l.Category);
            o.Kv("lan_private", l.Private ? "1" : "0");
            if (!l.Private) o.Kv("warn", "This PC's address " + l.Ip + " is not a private home-network address, so Setup adds no firewall rules: Domovoi will answer on this PC only.");
            if (l.Category == "Public") o.Kv("warn", "Windows treats this network as Public. Domovoi's firewall rules name your subnet, so phones and satellites on it can still connect.");
        }

        public static List<string> HostsToCheck(bool haveImage)
        {
            var hosts = new List<string>(InternetHosts);
            if (haveImage) hosts.Remove(UbuntuImageHost);
            return hosts;
        }

        static void Internet(Output o, bool haveImage)
        {
            var failed = new List<string>();
            var gate = new object();
            var threads = new List<Thread>();
            foreach (string h in HostsToCheck(haveImage))
            {
                string host = h;
                var t = new Thread(delegate ()
                {
                    if (!Reachable("https://" + host + "/")) lock (gate) failed.Add(host);
                });
                t.IsBackground = true;
                t.Start();
                threads.Add(t);
            }
            foreach (var t in threads) t.Join(20000);
            failed.Sort();
            o.Kv("internet", failed.Count == 0 ? "ok" : "fail");
            if (failed.Count > 0)
            {
                o.Kv("internet_unreachable", string.Join(",", failed.ToArray()));
                o.Kv("fatal", (haveImage ? "Setup needs the internet to update Domovoi." : "Setup needs the internet to download Domovoi (about 10.5-13.5 GB).")
                    + " It could not reach " + string.Join(", ", failed.ToArray()) + ". Check this PC's connection and try again; if it is connected, one of those sites may be down for a while.");
            }
            // The core's connectivity probe dials 1.1.1.1:443 by default
            // (domovoi/config.py); some networks block it.
            string probe = null;
            foreach (string target in new[] { "1.1.1.1", "9.9.9.9" })
                if (Dial(target, 443)) { probe = target + ":443"; break; }
            o.Kv("probe_target", probe ?? "");
        }

        internal static bool Reachable(string url)
        {
            NetGuard.Check(url);
            try
            {
                var req = (HttpWebRequest)WebRequest.Create(url);
                req.Method = "HEAD";
                req.Timeout = 10000;
                req.AllowAutoRedirect = false;
                req.UserAgent = "DomovoiSetup/0.1";
                using (req.GetResponse()) return true;
            }
            catch (WebException e)
            {
                // Any HTTP answer, even 403 or 405, means the host is reachable.
                if (e.Response != null) { e.Response.Close(); return true; }
                return false;
            }
        }

        internal static bool Dial(string ip, int port)
        {
            NetGuard.CheckHost(ip);
            try
            {
                using (var c = new TcpClient())
                {
                    IAsyncResult ar = c.BeginConnect(ip, port, null, null);
                    if (!ar.AsyncWaitHandle.WaitOne(5000)) return false;
                    c.EndConnect(ar);
                    return true;
                }
            }
            catch (SocketException) { return false; }
        }
    }
}
