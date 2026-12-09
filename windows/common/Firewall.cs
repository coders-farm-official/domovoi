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
            sb.Append(Head());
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
            return Head() + RemoveBody();
        }

        // What FirewallTask runs once at the next startup, as SYSTEM: the
        // same removal, but only while Domovoi is not installed (no
        // DomovoiHost service: a Domovoi installed again since looks after
        // its own rules, which this must never take away), then the task
        // unregisters itself whatever happened, so it runs once. Right
        // after startup the firewall service may not answer yet (review of
        // 262015c01): the task starts StartupDelay after boot, and a failed
        // try is repeated up to StartupTries times, StartupRetrySeconds
        // apart, before it gives up.
        public const string StartupDelay = "PT2M";
        public const int StartupTries = 5, StartupRetrySeconds = 30;

        public static string RemoveAtStartupScript()
        {
            return Head()
                + "try {\n"
                + "if (-not (Get-Service -Name " + Q(Paths.ServiceName) + " -ErrorAction SilentlyContinue)) {\n"
                + "for ($try = 1; ; $try++) {\n"
                + "try {\n"
                + RemoveBody()
                + "break\n"
                + "} catch {\n"
                + "if ($try -ge " + StartupTries.ToString(System.Globalization.CultureInfo.InvariantCulture) + ") { throw }\n"
                + "Start-Sleep -Seconds " + StartupRetrySeconds.ToString(System.Globalization.CultureInfo.InvariantCulture) + "\n"
                + "}\n"
                + "}\n"
                + "}\n"
                + "} finally {\n"
                + "Unregister-ScheduledTask -TaskName " + Q(FirewallTask.TaskName) + " -TaskPath '\\' -Confirm:$false -ErrorAction SilentlyContinue\n"
                + "}\n";
        }

        // The start of every script here: stop at the first real error, no
        // progress records (they fill the error stream Steps.PowerShell
        // reports), and Read-DomovoiRules, which runs one Get- (called with
        // -ErrorAction Stop, so a non-terminating error such as access
        // denied is a failure too) and counts exactly these as "nothing
        // there", an empty list:
        //   * no such rule: the CIM cmdlets' "No MSFT_... objects found"
        //     (FullyQualifiedErrorId CmdletizationQuery_NotFound_...);
        //   * no Hyper-V firewall on this Windows: the cmdlet isn't there
        //     (CommandNotFoundException), or WMI has no such class or
        //     namespace or doesn't support it (a CimException, also inside
        //     the cmdlet's CimJobException, whose NativeErrorCode is
        //     InvalidClass, InvalidNamespace or NotSupported).
        // Anything else still throws: a failed listing is never "no rules"
        // (2026-12-07 VM test: the uninstall's listing failed after the
        // rules were gone).
        static string Head()
        {
            return "$ErrorActionPreference = 'Stop'\n"
                + "$ProgressPreference = 'SilentlyContinue'\n"
                + "function Test-DomovoiNone($e) {\n"
                + "  $id = [string]$e.FullyQualifiedErrorId\n"
                + "  if ($id -like 'CmdletizationQuery_NotFound*' -or $id -like 'CommandNotFoundException*') { return $true }\n"
                + "  for ($x = $e.Exception; $x -ne $null; $x = $x.InnerException) {\n"
                + "    if ($x.GetType().FullName -eq 'Microsoft.Management.Infrastructure.CimException' -and @('InvalidClass', 'InvalidNamespace', 'NotSupported') -contains [string]$x.NativeErrorCode) { return $true }\n"
                + "  }\n"
                + "  return $false\n"
                + "}\n"
                + "function Read-DomovoiRules([scriptblock]$Get) {\n"
                + "  try { @(& $Get) }\n"
                + "  catch { if (Test-DomovoiNone $_) { Write-Verbose ('none: ' + $_) } else { throw } }\n"
                + "}\n";
        }

        static string RemoveBody()
        {
            // Get- then Remove- by exact name, so nothing but our own rules
            // (Name starts with Domovoi-) can go, whatever the cmdlet does
            // with wildcards.
            // VMCreatorId reads back as {40E0AC32-...}; braces dropped on
            // both sides so either spelling matches (-eq ignores case).
            return "$domovoiRules = @(Read-DomovoiRules { Get-NetFirewallHyperVRule -ErrorAction Stop } | Where-Object { $_.Name -like "
                + Q(RulePrefix + "*") + " -and ([string]$_.VMCreatorId -replace '[{}]', '') -eq "
                + Q(WslVmCreatorId.Trim('{', '}')) + " })\n"
                + "foreach ($r in $domovoiRules) { Remove-NetFirewallHyperVRule -Name $r.Name; Write-Output ('removed ' + $r.Name) }\n"
                + MdnsRemoveBody();
        }

        public static string ListScript()
        {
            return Head()
                + "Read-DomovoiRules { Get-NetFirewallHyperVRule -ErrorAction Stop } | Where-Object { $_.Name -like "
                + Q(RulePrefix + "*") + " } | ForEach-Object { Write-Output ('rule ' + $_.Name) }\n"
                + "Read-DomovoiRules { Get-NetFirewallRule -Name " + Q(MdnsRuleName) + " -ErrorAction Stop } | ForEach-Object { Write-Output ('rule ' + $_.Name) }\n";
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
            return Head()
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
            return "foreach ($r in @(Read-DomovoiRules { Get-NetFirewallRule -Name " + Q(MdnsRuleName) + " -ErrorAction Stop })) { Remove-NetFirewallRule -Name $r.Name; Write-Output ('removed ' + $r.Name) }\n";
        }
    }

    // PowerShell's error stream as words: with its output redirected,
    // powershell.exe writes it as CLIXML, and the 600 characters
    // Steps.PowerShell kept of the uninstall's failure (2026-12-07 VM test)
    // were all progress records, the error itself cut off. Only the
    // <S S="Error"> strings, unescaped, one space between them; anything
    // that isn't CLIXML as it is.
    public static class PsErrorText
    {
        static readonly Regex ErrorString = new Regex("<S S=\"Error\">(.*?)</S>", RegexOptions.Singleline);
        static readonly Regex Escape = new Regex("_x([0-9A-Fa-f]{4})_");

        public static string Plain(string stderr)
        {
            string t = (stderr ?? "").Trim();
            if (!t.StartsWith("#< CLIXML", StringComparison.Ordinal)) return t;
            var sb = new StringBuilder();
            foreach (Match m in ErrorString.Matches(t))
            {
                string line = Escape.Replace(m.Groups[1].Value, x => ((char)Convert.ToInt32(x.Groups[1].Value, 16)).ToString());
                line = line.Replace("&lt;", "<").Replace("&gt;", ">").Replace("&quot;", "\"").Replace("&apos;", "'").Replace("&amp;", "&");
                line = Regex.Replace(line, "\\s+", " ").Trim();
                if (line.Length == 0) continue;
                if (sb.Length > 0) sb.Append(' ');
                sb.Append(line);
            }
            return sb.Length > 0 ? sb.ToString() : "(no error text; only progress records)";
        }
    }
}
