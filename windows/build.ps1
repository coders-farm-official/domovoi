<#
.SYNOPSIS
Builds the Windows installer.

.DESCRIPTION
1. DomovoiHost.exe, DomovoiSetupHelper.exe and DomovoiTray.exe (the
   notification-area icon), with the C# compiler that ships inside .NET
   Framework 4.8.1 (C# 5; nothing to install).
2. The unit tests in tests\Tests.cs (the same compiler), run at once.
3. DomovoiSatelliteSetup.exe (installer\DomovoiSatelliteSetup.iss: the
   double-click Setup that makes a spare Windows PC a room), then
   DomovoiSetup.exe, which carries it, with Inno Setup 6's ISCC.exe.

Output goes to windows\build\ (ignored by git). Windows PowerShell 5.1.
Building changes nothing on this PC beyond that folder.

.PARAMETER SkipInstaller
Stop after the tests (no Inno Setup needed).

.PARAMETER Iscc
Path to ISCC.exe. Default: Inno Setup 6 per-user, then machine-wide.

.PARAMETER Sign
Code signing is on hold (owner decision 2026-10-11; PLAN.md section 10):
builds are unsigned. The switch and Invoke-Sign below are the place it
goes back in; today -Sign refuses.

.PARAMETER Pin
Before building, move every pin that belongs to the commit Setup installs,
together, in installer\pins.iss: DomovoiCommit (the commit), DomovoiChannel
(-Channel), ProvisionSha256 (that commit's scripts/linux/provision.sh, the
bytes GitHub serves; LF only), ProvisionBundled (off: provision.sh is
fetched from that commit), DashboardTabRoutes (whether its dashboard has
the tab addresses), DashboardWelcome (whether its dashboard greets an
unclaimed house with the first-run welcome) and ProvisionAiChoice (whether its provision.sh takes
--ai-models / --no-ai-models: Setup asks about AI chat and questions only
then). Takes a release tag (v1.0.0, v1.0.0-rc2: refs/tags only,
never a branch) or a full commit SHA, which must be in this clone and on
origin/main's history. The release scripts run it for the tag
(design-notes V1-RELEASE-PLAN 3.2); pins.iss then changes, and is
committed after the tag.

.PARAMETER Channel
With -Pin: stable (the default: the install follows releases only) or
main. stable needs a commit a v* tag names.

.PARAMETER PinOnly
With -Pin: rewrite the pins and stop, building nothing.

.PARAMETER PinsFile
With -Pin: the pins file to rewrite (default installer\pins.iss; the tests
pass a copy).
#>
[CmdletBinding()]
param(
    [switch]$SkipInstaller,
    [switch]$SkipTests,
    [string]$Iscc,
    [switch]$Sign,
    [string]$Pin,
    [ValidateSet('stable', 'main')]
    [string]$Channel = 'stable',
    [switch]$PinOnly,
    [string]$PinsFile
)

Set-StrictMode -Version 2
$ErrorActionPreference = 'Stop'

# git's stdout as bytes (PowerShell 5.1 would decode a native program's
# output as text, and provision.sh's hash is of its exact bytes).
function Invoke-GitBytes([string]$Git, [string[]]$GitArgs) {
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $Git
    $psi.Arguments = ($GitArgs | ForEach-Object { '"' + ($_ -replace '"', '\"') + '"' }) -join ' '
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.CreateNoWindow = $true
    $p = [System.Diagnostics.Process]::Start($psi)
    $err = $p.StandardError.ReadToEndAsync()
    $ms = New-Object System.IO.MemoryStream
    $p.StandardOutput.BaseStream.CopyTo($ms)
    $p.WaitForExit()
    if ($p.ExitCode -ne 0) { throw ('git ' + ($GitArgs -join ' ') + ' failed: ' + $err.Result.Trim()) }
    return ,$ms.ToArray()
}

function Invoke-GitText([string]$Git, [string[]]$GitArgs) {
    $bytes = Invoke-GitBytes $Git $GitArgs
    return [System.Text.Encoding]::UTF8.GetString($bytes).Trim()
}

# Replace the one line matching $Pattern in $Text, or stop.
function Set-PinLine([string]$Text, [string]$Pattern, [string]$Line) {
    $rx = New-Object System.Text.RegularExpressions.Regex($Pattern, [System.Text.RegularExpressions.RegexOptions]::Multiline)
    $n = $rx.Matches($Text).Count
    if ($n -ne 1) { throw "pins.iss: expected one line matching $Pattern, found $n" }
    return $rx.Replace($Text, $Line.Replace('$', '$$'))
}

function Set-Pins([string]$Ref, [string]$Channel, [string]$File) {
    $repo = Split-Path -Parent $here
    $git = (Get-Command git -ErrorAction Stop).Source
    if ($Ref -match '^[0-9a-f]{40}$') { $spec = $Ref + '^{commit}' }
    elseif ($Ref -match '^v[0-9]') { $spec = 'refs/tags/' + $Ref + '^{commit}' }
    else { throw "-Pin takes a release tag (v1.0.0) or a full 40-character commit SHA, never a branch: $Ref" }
    $sha = Invoke-GitText $git @('-C', $repo, 'rev-parse', '--verify', '--quiet', $spec)
    if ($sha -notmatch '^[0-9a-f]{40}$') { throw "$Ref is not a commit in this clone (git fetch --tags first)" }
    # On origin/main's history, as this clone last fetched it; a clone
    # without origin/main can't tell, so it doesn't pin (rc2 review C9).
    try { [void](Invoke-GitText $git @('-C', $repo, 'rev-parse', '--verify', '--quiet', 'refs/remotes/origin/main')) }
    catch { throw "this clone has no origin/main to check $Ref against (git fetch origin first)" }
    try { [void](Invoke-GitBytes $git @('-C', $repo, 'merge-base', '--is-ancestor', $sha, 'refs/remotes/origin/main')) }
    catch { throw "$Ref ($sha) is not on origin/main's history, so a household's updates could never fast-forward from it" }
    $tags = Invoke-GitText $git @('-C', $repo, 'tag', '--points-at', $sha, '--list', 'v[0-9]*')
    if ($Channel -eq 'stable' -and -not $tags) {
        throw "$Ref ($sha) is not a release: no v* tag names it, so the stable channel would not hold it. Pin the release's tag, or pass -Channel main"
    }
    $script = Invoke-GitBytes $git @('-C', $repo, 'cat-file', 'blob', ($sha + ':scripts/linux/provision.sh'))
    if ([Array]::IndexOf($script, [byte]13) -ge 0) { throw "provision.sh at $sha has CR line endings; Setup checks the bytes GitHub serves" }
    $text = [System.Text.Encoding]::UTF8.GetString($script)
    if (-not ($text.Contains("`n  --stop-before STEP ") -and $text.Contains('start_diagnostics()'))) {
        throw "provision.sh at $sha lacks --stop-before or the start diagnostics, which DomovoiHost relies on"
    }
    $hasher = [System.Security.Cryptography.SHA256]::Create()
    $provSha = (($hasher.ComputeHash($script) | ForEach-Object { $_.ToString('x2') }) -join '')
    $jsx = [System.Text.Encoding]::UTF8.GetString((Invoke-GitBytes $git @('-C', $repo, 'cat-file', 'blob', ($sha + ':web/static/components.jsx'))))
    # The dashboard's SETUP_ROUTE. Setup opens #settings/configuration/setup
    # (DomovoiSetup.iss, DashboardRoute), which reaches the first-run admin
    # setup under either spelling the route has had: settings/configuration
    # until Settings' regroup of 2026-10-21, settings/advanced since (the old
    # one is an alias). A spelling not in this list stops the pin rather than
    # quietly turning the tab addresses off; test_windows_installer.py holds
    # the list to the dashboard's current SETUP_ROUTE.
    $setupRoutes = @('settings/configuration/setup', 'settings/advanced/setup')
    $routeMatch = [regex]::Match($jsx, "(?m)^const SETUP_ROUTE = '([^']*)';")
    $routes = $routeMatch.Success
    if ($routes -and ($setupRoutes -cnotcontains $routeMatch.Groups[1].Value)) {
        throw ("the dashboard at $sha has SETUP_ROUTE '" + $routeMatch.Groups[1].Value + "', which build.ps1 doesn't know: check that Setup's link still lands on the admin setup, then add it to `$setupRoutes")
    }
    # The first-run welcome (components.jsx FirstRunWelcome, 2026-11-04):
    # its dashboard opens it at Setup's address, and the last page's steps
    # then name the welcome's words instead of the admin setup dialog's.
    $welcome = [regex]::IsMatch($jsx, "(?m)^const FirstRunWelcome = ")
    # The usage lines ProvisionScript.SupportsAiChoice looks for.
    $aiChoice = $text.Contains("`n  --ai-models ") -and $text.Contains("`n  --no-ai-models ")

    $pins = [System.IO.File]::ReadAllText($File)
    if ($pins.Contains("`r")) { throw "$File has CR line endings" }
    $pins = Set-PinLine $pins '^#define DomovoiCommit "[0-9a-f]{40}"$' ('#define DomovoiCommit "' + $sha + '"')
    $pins = Set-PinLine $pins '^#define DomovoiChannel "[a-z]+"$' ('#define DomovoiChannel "' + $Channel + '"')
    $pins = Set-PinLine $pins '^#define ProvisionSha256 "[0-9a-f]{64}"$' ('#define ProvisionSha256 "' + $provSha + '"')
    $pins = Set-PinLine $pins '^(; )?#define ProvisionBundled[ \t]*$' '; #define ProvisionBundled'
    if ($routes) { $line = '#define DashboardTabRoutes' } else { $line = '; #define DashboardTabRoutes' }
    $pins = Set-PinLine $pins '^(; )?#define DashboardTabRoutes[ \t]*$' $line
    if ($welcome) { $line = '#define DashboardWelcome' } else { $line = '; #define DashboardWelcome' }
    $pins = Set-PinLine $pins '^(; )?#define DashboardWelcome[ \t]*$' $line
    if ($aiChoice) { $line = '#define ProvisionAiChoice' } else { $line = '; #define ProvisionAiChoice' }
    $pins = Set-PinLine $pins '^(; )?#define ProvisionAiChoice[ \t]*$' $line
    [System.IO.File]::WriteAllBytes($File, [System.Text.Encoding]::ASCII.GetBytes($pins))
    $tagText = if ($tags) { ' (' + (($tags -split "`n") -join ', ') + ')' } else { '' }
    Write-Output ("pinned $sha$tagText, channel $Channel, provision.sh sha256 $provSha (" + $script.Length + " bytes, fetched from that commit), tab addresses " + $(if ($routes) { 'on' } else { 'off' }) + ", welcome " + $(if ($welcome) { 'on' } else { 'off' }) + ", AI question " + $(if ($aiChoice) { 'on' } else { 'off' }) + ": $File")
}

# Disabled hook: when signing comes back, sign DomovoiHost.exe and
# DomovoiSetupHelper.exe before ISCC packs them, and DomovoiSetup.exe after
# (Inno's SignTool directive can sign the setup and the uninstaller).
# DomovoiSatelliteSetup.iss is ready for it: compiled with /DSignSetup and
# /Sdomovoi=<sign command>, its SignTool=domovoi line signs that Setup.
function Invoke-Sign([string[]]$Files) {
    throw 'Code signing is on hold (PLAN.md section 10): this build stays unsigned.'
}
if ($Sign) { Invoke-Sign @() }

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
if ($Pin) {
    if (-not $PinsFile) { $PinsFile = Join-Path $here 'installer\pins.iss' }
    Set-Pins $Pin $Channel $PinsFile
    if ($PinOnly) { return }
} elseif ($PinOnly -or $PinsFile) {
    throw '-PinOnly and -PinsFile go with -Pin'
}
$out = Join-Path $here 'build'
$bin = Join-Path $out 'bin'
$obj = Join-Path $out 'obj'
New-Item -ItemType Directory -Force -Path $bin, $obj | Out-Null

$fw = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319'
$csc = Join-Path $fw 'csc.exe'
if (-not (Test-Path -LiteralPath $csc)) { throw "No in-box C# compiler at $csc (.NET Framework 4.8.1 is part of Windows 11)." }

$refs = @('System.dll', 'System.Core.dll', 'System.Web.Extensions.dll', 'System.ServiceProcess.dll',
          'System.Management.dll', 'System.Security.dll', 'System.Numerics.dll') | ForEach-Object { '/r:' + (Join-Path $fw $_) }
# The commit this build is made from, compiled into every exe
# (common\UpdateRun.cs BuildVersion.Commit): DomovoiHost tells the Linux
# side, and the dashboard's Version card shows it beside the version.
$buildCommit = ''
$gitCmd = Get-Command git -ErrorAction SilentlyContinue
if ($gitCmd) {
    try { $buildCommit = Invoke-GitText $gitCmd.Source @('-C', (Split-Path -Parent $here), 'rev-parse', 'HEAD') } catch { $buildCommit = '' }
}
if ($buildCommit -notmatch '^[0-9a-f]{40}$') { $buildCommit = '' }
$buildInfo = Join-Path $obj 'BuildInfo.g.cs'
$buildInfoText = "// Written by windows\build.ps1; not in git.`nnamespace Domovoi.Windows { public static class BuildInfo { public const string Commit = `"$buildCommit`"; } }`n"
[System.IO.File]::WriteAllText($buildInfo, $buildInfoText, (New-Object System.Text.UTF8Encoding($false)))
$common = @(Get-ChildItem -LiteralPath (Join-Path $here 'common') -Filter '*.cs' | Sort-Object Name | ForEach-Object { $_.FullName }) + @($buildInfo)
# Domovoi's release key, its public half (docs/WINDOWS_HOST.md, "The release
# key"): embedded in every exe, so the tray checks a downloaded Setup against
# it (common\ReleaseSignature.cs). A build without the file has none, and no
# Windows update step: the tray then says to run the newer Setup by hand.
$releaseKey = Join-Path $here 'installer\release-signing.pub'
$keyArg = @()
if (Test-Path -LiteralPath $releaseKey) {
    $keyText = [System.IO.File]::ReadAllText($releaseKey)
    if ($keyText -notmatch '\Assh-ed25519 [A-Za-z0-9+/=]+( [^\r\n]*)?\r?\n?\z') { throw "$releaseKey is not one OpenSSH ed25519 public key line" }
    $keyArg = @('/resource:' + $releaseKey + ',Domovoi.ReleaseSigning.pub')
    Write-Output "release key: $releaseKey"
} else {
    Write-Output "release key: none ($releaseKey is missing), so this build has no Windows update step"
}
$manifest = Join-Path $here 'common\asInvoker.manifest.xml'

# The tray's windows (WinForms), its icon pictures and the card zip.
$trayRefs = @('System.Windows.Forms.dll', 'System.Drawing.dll', 'System.IO.Compression.dll',
              'System.IO.Compression.FileSystem.dll') | ForEach-Object { '/r:' + (Join-Path $fw $_) }

function Invoke-Csc([string]$OutFile, [string[]]$Sources, [string[]]$ExtraArgs, [string]$Target = 'exe') {
    $cscArgs = @('/nologo', '/noconfig', "/target:$Target", '/platform:x64', '/optimize+', '/warn:4', '/warnaserror+',
              '/utf8output', "/out:$OutFile") + $refs + $ExtraArgs + $Sources
    & $csc @cscArgs | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "csc failed for $OutFile" }
}

$manifestArg = '/win32manifest:' + $manifest
# Domovoi's icon (installer\art\make_art.py makes it from docs/assets/domovoi-icon.png).
$iconArg = '/win32icon:' + (Join-Path $here 'installer\art\domovoi.ico')
Invoke-Csc (Join-Path $bin 'DomovoiHost.exe') ($common + @(Get-ChildItem -LiteralPath (Join-Path $here 'host') -Filter '*.cs' | ForEach-Object { $_.FullName })) (@($manifestArg, $iconArg) + $keyArg)
# The helper draws the setup-code QR (helper\SetupQr.cs) with the tray's encoder.
# Its few windows (AdminResetStep.cs) are WinForms.
Invoke-Csc (Join-Path $bin 'DomovoiSetupHelper.exe') ($common + @(Get-ChildItem -LiteralPath (Join-Path $here 'helper') -Filter '*.cs' | ForEach-Object { $_.FullName }) + @(Join-Path $here 'tray\Qr.cs')) (@($manifestArg, $iconArg) + $trayRefs + $keyArg)
# The tray: a Windows app (no console), its own manifest (DPI aware), the
# icon embedded for the notification area too.
$traySrc = @(Get-ChildItem -LiteralPath (Join-Path $here 'tray') -Filter '*.cs' | Sort-Object Name | ForEach-Object { $_.FullName })
$trayIcon = '/resource:' + (Join-Path $here 'installer\art\domovoi.ico') + ',Domovoi.Tray.domovoi.ico'
Invoke-Csc (Join-Path $bin 'DomovoiTray.exe') ($common + $traySrc) (@(('/win32manifest:' + (Join-Path $here 'tray\tray.manifest.xml')), $iconArg, $trayIcon) + $trayRefs + $keyArg) 'winexe'
Write-Output "built $bin\DomovoiHost.exe, $bin\DomovoiSetupHelper.exe and $bin\DomovoiTray.exe"

if (-not $SkipTests) {
    # The tests parse the generated firewall scripts with PowerShell's own
    # parser, so they reference this PowerShell's engine assembly.
    $sma = [psobject].Assembly.Location
    $testExe = Join-Path $obj 'DomovoiWindowsTests.exe'
    # The helper's and the host's sources are compiled in too (their own
    # Main methods are skipped with /main), so the tests see the same code
    # the exes run.
    $helperSrc = @(Get-ChildItem -LiteralPath (Join-Path $here 'helper') -Filter '*.cs' | ForEach-Object { $_.FullName })
    $hostSrc = @(Get-ChildItem -LiteralPath (Join-Path $here 'host') -Filter '*.cs' | ForEach-Object { $_.FullName })
    # The tray's too (TrayTests.cs: its card goldens, tests\card-goldens.json,
    # and QrReference.cs, matrices from an independent QR encoder).
    # LanNameTests.cs: the network name (domovoi/lan_name/vectors.json).
    # KitTests.cs: the offline kit, against tests\kit-fixture (signed like release-sig).
    # UpdateTests.cs: the Windows update, its signatures checked against
    # tests\release-sig (a throwaway key's; the test exe embeds no release key).
    $testSrc = @('Tests.cs', 'TrayTests.cs', 'QrReference.cs', 'UpdateTests.cs', 'LanNameTests.cs', 'KitTests.cs', 'KeepIdentityTests.cs', 'MemoryTests.cs', 'AdminResetTests.cs') | ForEach-Object { Join-Path $here ('tests\' + $_) }
    Invoke-Csc $testExe ($common + $helperSrc + $hostSrc + $traySrc + $testSrc) (@("/r:$sma", '/main:Tests', $trayIcon) + $trayRefs)
    & $testExe
    if ($LASTEXITCODE -ne 0) { throw "unit tests failed" }
}

if (-not $SkipInstaller) {
    if (-not $Iscc) {
        foreach ($c in @((Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'),
                         (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
                         (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe'))) {
            if (Test-Path -LiteralPath $c) { $Iscc = $c; break }
        }
    }
    if (-not $Iscc) { throw 'Inno Setup 6 not found (ISCC.exe). Install it, or pass -Iscc.' }
    # The satellite Setup first: DomovoiSetup.exe carries it.
    & $Iscc '/Q' "/O$out" (Join-Path $here 'installer\DomovoiSatelliteSetup.iss')
    if ($LASTEXITCODE -ne 0) { throw 'ISCC failed for DomovoiSatelliteSetup.iss' }
    & $Iscc '/Q' "/O$out" (Join-Path $here 'installer\DomovoiSetup.iss')
    if ($LASTEXITCODE -ne 0) { throw 'ISCC failed' }
    foreach ($name in 'DomovoiSetup.exe', 'DomovoiSatelliteSetup.exe') {
        $setup = Join-Path $out $name
        $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $setup).Hash.ToLowerInvariant()
        Write-Output "built $setup ($((Get-Item -LiteralPath $setup).Length) bytes, sha256 $hash)"
    }
}
