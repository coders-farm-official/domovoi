// The Hyper-V firewall rules Domovoi owns (PLAN 4.10). WSL's VMs sit
// behind the Hyper-V firewall, whose default inbound action is Block; each
// rule allows one Domovoi port range in, for WSL's VM creator, from the
// household's subnet only. New-NetFirewallHyperVRule takes no LocalSubnet
// keyword, so the subnet is spelled out ([verified] PLAN 4.10; MS Learn
// New-NetFirewallHyperVRule). Never flip DefaultInboundAction.
//
// The rules match WSL's VM creator, so they apply to every WSL VM on this
// PC, not only Domovoi's: a household distro in mirrored mode listening on
// one of these ports would be reachable from the LAN too.
//
// One rule is not for the LAN: fast transfer's UDP port, from any address,
// only while an admin has fast transfer on (FastTransferAddScript below).

using System;
using System.Collections.Generic;
using System.Text;
using System.Text.RegularExpressions;

namespace Domovoi.Windows
{
    public sealed class FirewallRule
    {
        public string Name;
        public string DisplayName;
        public string LocalPorts;
        public string RemoteAddress;
    }

    public static class Firewall
    {
        // WSL's VM creator id (BRIEF.md; Get-NetFirewallHyperVVMCreator names it "WSL").
        public const string WslVmCreatorId = "{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}";
        public const string RulePrefix = "Domovoi-";

        static readonly Regex SafeName = new Regex(@"^Domovoi-[A-Za-z]+-[0-9]+(-[0-9]+)?\z");
        static readonly Regex SafePorts = new Regex(@"^[0-9]{1,5}(-[0-9]{1,5})?\z");

        public static List<FirewallRule> Plan(string subnetCidr)
        {
            return Plan(subnetCidr, true);
        }

        // shortAddress false leaves the port-80 rule out (WIN-10:
        // ShortAddressSwitch.RuleWanted); the script that adds the plan takes
        // every Domovoi rule away first, so an earlier one goes too.
        public static List<FirewallRule> Plan(string subnetCidr, bool shortAddress)
        {
            if (!Lan.IsCidr(subnetCidr)) throw new ArgumentException("not a subnet: " + subnetCidr);
            string net = subnetCidr.Substring(0, subnetCidr.IndexOf('/'));
            if (!Lan.IsPrivateIPv4(net)) throw new ArgumentException("not a private (home network) subnet: " + subnetCidr);
            var rules = new List<FirewallRule>();
            foreach (var s in DomovoiPorts.All)
            {
                if (!s.Lan) continue;
                if (!shortAddress && s.First == DomovoiPorts.ShortAddressPort) continue;
                var r = new FirewallRule();
                r.Name = s.RuleName;
                r.DisplayName = "Domovoi: " + s.What + " (TCP " + s.Ports + ", from " + subnetCidr + ")";
                r.LocalPorts = s.Ports;
                r.RemoteAddress = subnetCidr;
                rules.Add(r);
            }
            return rules;
        }

        static string Q(string s)
        {
            // PowerShell single-quoted string: only ' needs doubling.
            return "'" + s.Replace("'", "''") + "'";
        }

        // A PowerShell 5.1 script that removes every Domovoi- rule for WSL's
        // VM creator and adds these. Idempotent: run it again with the same
        // or a new subnet and the result is the same set of rules.
        public static string AddScript(List<FirewallRule> rules)
        {
            var sb = new StringBuilder();
            sb.Append("$ErrorActionPreference = 'Stop'\n");
            sb.Append(RemoveBody());
            foreach (var r in rules)
            {
                if (!SafeName.IsMatch(r.Name) || !SafePorts.IsMatch(r.LocalPorts) || !Lan.IsCidr(r.RemoteAddress))
                    throw new ArgumentException("refusing an unexpected rule: " + r.Name);
                sb.Append("New-NetFirewallHyperVRule -Name ").Append(Q(r.Name))
                  .Append(" -DisplayName ").Append(Q(r.DisplayName))
                  .Append(" -Direction Inbound -VMCreatorId ").Append(Q(WslVmCreatorId))
                  .Append(" -Protocol TCP -LocalPorts ").Append(Q(r.LocalPorts))
                  .Append(" -RemoteAddresses ").Append(Q(r.RemoteAddress))
                  .Append(" -Action Allow -Enabled True | Out-Null\n");
                sb.Append("Write-Output ").Append(Q("added " + r.Name)).Append("\n");
            }
            return sb.ToString();
        }

        public static string RemoveScript()
        {
            return "$ErrorActionPreference = 'Stop'\n" + RemoveBody();
        }

        static string RemoveBody()
        {
            // Get- then Remove- by exact name, so nothing but our own rules
            // (Name starts with Domovoi-) can go, whatever the cmdlet does
            // with wildcards.
            // VMCreatorId reads back as {40E0AC32-...}; braces dropped on
            // both sides so either spelling matches (-eq ignores case).
            return "$domovoiRules = @(Get-NetFirewallHyperVRule -ErrorAction SilentlyContinue | Where-Object { $_.Name -like "
                + Q(RulePrefix + "*") + " -and ([string]$_.VMCreatorId -replace '[{}]', '') -eq "
                + Q(WslVmCreatorId.Trim('{', '}')) + " })\n"
                + "foreach ($r in $domovoiRules) { Remove-NetFirewallHyperVRule -Name $r.Name; Write-Output ('removed ' + $r.Name) }\n"
                + MdnsRemoveBody();
        }

        public static string ListScript()
        {
            return "$ErrorActionPreference = 'Stop'\n"
                + "Get-NetFirewallHyperVRule -ErrorAction SilentlyContinue | Where-Object { $_.Name -like "
                + Q(RulePrefix + "*") + " } | ForEach-Object { Write-Output ('rule ' + $_.Name) }\n"
                + "Get-NetFirewallRule -Name " + Q(MdnsRuleName) + " -ErrorAction SilentlyContinue | ForEach-Object { Write-Output ('rule ' + $_.Name) }\n";
        }

        // -- the network name's rule (MdnsResponder.cs) ------------------
        //
        // Not a Hyper-V rule: DomovoiHost.exe itself answers mDNS on the
        // Windows side (LanNameHost.cs), and inbound UDP to a program is
        // blocked unless a rule allows it (the built-in "mDNS (UDP-In)" rule
        // covers Windows' own dnscache only; the spike's finding 7). One
        // Windows Defender Firewall rule: inbound UDP 5353, that program only,
        // from the local subnet, on Private and Domain networks (owner,
        // 2026-11-11: a network marked Public isn't trusted with it).
        public const string MdnsRuleName = "Domovoi-mDNS-5353";
        public const string MdnsProfiles = "Private,Domain";

        // Add (or put back) the rule for the DomovoiHost.exe at hostExe.
        public static string MdnsAddScript(string hostExe)
        {
            if (hostExe == null || hostExe.Length > 260 || !System.IO.Path.IsPathRooted(hostExe)
                || !hostExe.EndsWith("\\DomovoiHost.exe", StringComparison.OrdinalIgnoreCase)
                || hostExe.IndexOfAny(new[] { '\'', '"', '`', '\r', '\n', '$' }) >= 0)
                throw new ArgumentException("refusing an unexpected program path: " + hostExe);
            return "$ErrorActionPreference = 'Stop'\n"
                + MdnsRemoveBody()
                + "New-NetFirewallRule -Name " + Q(MdnsRuleName)
                + " -DisplayName " + Q("Domovoi: network name (mDNS, UDP 5353)")
                + " -Description " + Q("Lets other devices on your home network find this PC as domovoi.local. Added by Domovoi Setup; removed when Domovoi is uninstalled.")
                + " -Direction Inbound -Protocol UDP -LocalPort 5353 -Program " + Q(hostExe)
                + " -RemoteAddress LocalSubnet -Profile " + MdnsProfiles + " -Action Allow -Enabled True | Out-Null\n"
                + "Write-Output " + Q("added " + MdnsRuleName) + "\n";
        }

        static string MdnsRemoveBody()
        {
            return "foreach ($r in @(Get-NetFirewallRule -Name " + Q(MdnsRuleName) + " -ErrorAction SilentlyContinue)) { Remove-NetFirewallRule -Name $r.Name; Write-Output ('removed ' + $r.Name) }\n";
        }

        // -- fast transfer's rule (TRANSPORT.md 1.3) ---------------------
        //
        // Faster direct connections between friend houses: the helper
        // (domovoi-fh-direct, domovoi/friend_houses/direct_runtime.py) runs
        // in the distro with host networking, so a friend house's UDP
        // packets reach WSL's VM, which sits behind the Hyper-V firewall
        // like the TCP ports above. One Hyper-V rule: inbound UDP, the
        // helper's one port only, from ANY remote address (a friend house
        // is on the internet, not the home network), on Private and Domain
        // networks only, as the mDNS rule (a network marked Public isn't
        // trusted with it). The port is the one the admin picked (6372 by
        // default, 1024-65535: domovoi/friend_houses/direct.py).
        //
        // Only while an admin has fast transfer on: the core writes
        // ~/.domovoi/fast_transfer.json (direct_service.py, _note_firewall),
        // DomovoiHost reads it as the service user and keeps the port in
        // host-state.json (FastTransferSwitch below), and Setup and every
        // update add the rule from there. DomovoiHost isn't an
        // administrator, so a switch turned on or off moves the rule at the
        // next update or Setup run, as the short address's does (WIN-10).
        // AddScript's removal takes an old rule away first (its name starts
        // with Domovoi-), and so does the uninstaller's RemoveScript.
        //
        // -Profiles is in the cmdlet's signature (a flags enum: Domain,
        // Private, Public; read on Windows 11 26300). [unverified: the P1
        // Windows spike] that a friend's packets reach the helper with this
        // rule, and that under mirrored networking no Windows Defender
        // Firewall rule is needed besides (the program is in the VM).
        public const string FastTransferRulePrefix = "Domovoi-FastTransfer-";
        public const int FastTransferDefaultPort = 6372;
        public const int FastTransferPortMin = 1024;
        public const int FastTransferPortMax = 65535;
        public const string FastTransferProfiles = "Private,Domain";

        public static bool FastTransferPortOk(int port)
        {
            return port >= FastTransferPortMin && port <= FastTransferPortMax;
        }

        public static string FastTransferRuleName(int port)
        {
            if (!FastTransferPortOk(port)) throw new ArgumentException("not a fast-transfer port: " + Inv.S(port));
            return FastTransferRulePrefix + Inv.S(port);
        }

        // Add (or put back) the rule for this port; an earlier fast-transfer
        // rule (another port) goes first.
        public static string FastTransferAddScript(int port)
        {
            string name = FastTransferRuleName(port);
            if (!SafeName.IsMatch(name)) throw new ArgumentException("refusing an unexpected rule: " + name);
            return "$ErrorActionPreference = 'Stop'\n"
                + "$old = @(Get-NetFirewallHyperVRule -ErrorAction SilentlyContinue | Where-Object { $_.Name -like "
                + Q(FastTransferRulePrefix + "*") + " })\n"
                + "foreach ($r in $old) { Remove-NetFirewallHyperVRule -Name $r.Name; Write-Output ('removed ' + $r.Name) }\n"
                + "New-NetFirewallHyperVRule -Name " + Q(name)
                + " -DisplayName " + Q("Domovoi: fast transfer (UDP " + Inv.S(port) + ")")
                + " -Direction Inbound -VMCreatorId " + Q(WslVmCreatorId)
                + " -Protocol UDP -LocalPorts " + Q(Inv.S(port))
                + " -Profiles " + FastTransferProfiles + " -Action Allow -Enabled True | Out-Null\n"
                + "Write-Output " + Q("added " + name) + "\n";
        }
    }

    // Fast transfer's switch as DomovoiHost reads it (Firewall.cs, fast
    // transfer's rule). The file is the core's
    // (domovoi/friend_houses/direct_service.py, firewall_state):
    // {"enabled": true, "port": 6372} while the helper should run,
    // {"enabled": false, "port": null} otherwise. DomovoiHost reads it every
    // HardwareLimits.Every as the service user, like the short address's
    // switch, and keeps the port in host-state.json ("fast_transfer_port",
    // 0 for off), where Setup and every update read it.
    public static class FastTransferSwitch
    {
        public const string ServiceUser = ShortAddressSwitch.ServiceUser;
        public const string StateFile = "/home/" + ServiceUser + "/.domovoi/fast_transfer.json";
        public const string HostStateKey = "fast_transfer_port";
        public const int MaxBytes = 4096;

        // As the service user, under timeout, never more than MaxBytes + 1.
        public static string[] ReadArgs(string distro)
        {
            return new[] { "-d", distro, "-u", ServiceUser, "--cd", "/", "--exec", "/usr/bin/timeout", "-s", "KILL", "5",
                           "/usr/bin/head", "-c", Inv.S(MaxBytes + 1), StateFile };
        }

        // The port while fast transfer is on. 0 (off: no rule, the safe
        // side) for no file (exitCode 1 from head), "enabled" anything but
        // true, a port outside 1024-65535, too much text or text that isn't
        // JSON. Null when the read itself failed (keep what was known).
        public static int? Parse(int exitCode, string stdout)
        {
            if (exitCode == 1) return 0;
            if (exitCode != 0 || stdout == null) return null;
            if (stdout.Length > MaxBytes) return 0;
            try
            {
                Dictionary<string, object> d = Json.ParseObject(stdout);
                if (Json.Bool(d, "enabled") != true) return 0;
                int? port = Json.Int(d, "port");
                if (port == null || !Firewall.FastTransferPortOk(port.Value)) return 0;
                return port.Value;
            }
            catch (FormatException) { return 0; }
        }

        // The port Setup and the update open, from host-state.json's value:
        // 0 (none) unless it is a valid port.
        public static int RulePort(int? stored)
        {
            if (stored == null || !Firewall.FastTransferPortOk(stored.Value)) return 0;
            return stored.Value;
        }
    }
}
