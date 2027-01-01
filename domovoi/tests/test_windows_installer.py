"""The Windows installer (windows/): its unit tests, and the files it must
agree with.

The installer is C# (.NET Framework 4.8.1, built with the compiler that
ships in Windows) and an Inno Setup 6 script, so its own tests are C#
too (windows/tests/Tests.cs, run by windows/build.ps1). This wrapper runs
that build on Windows and keeps the platform-neutral rules everywhere:
ASCII and LF in every source file, the pins well formed, provision.sh's
pin equal to the file at the pinned commit, and the repo's naming rules.

Nothing here installs anything: build.ps1 only writes windows/build/.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
WIN = REPO_ROOT / "windows"
PINS = WIN / "installer" / "pins.iss"
SCRIPT = WIN / "installer" / "DomovoiSetup.iss"
BUILD = WIN / "build.ps1"
DOC = REPO_ROOT / "docs" / "WINDOWS_HOST.md"

SOURCES = sorted(
    p
    for p in WIN.rglob("*")
    if p.is_file() and "build" not in p.relative_to(WIN).parts and p.suffix in {".cs", ".iss", ".ps1", ".xml", ".py", ".txt"}
)
ART = WIN / "installer" / "art"

POWERSHELL = shutil.which("powershell.exe") if sys.platform == "win32" else None
CSC = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
requires_windows_build = pytest.mark.skipif(
    sys.platform != "win32" or POWERSHELL is None or not CSC.is_file(),
    reason="the installer builds on Windows only (in-box .NET Framework C# compiler)",
)


def _pins() -> dict[str, str]:
    out: dict[str, str] = {}
    for line in PINS.read_text(encoding="ascii").splitlines():
        m = re.match(r'^#define (\w+) "([^"]*)"$', line)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def test_sources_exist():
    names = {p.name for p in SOURCES}
    for n in ("DomovoiSetup.iss", "pins.iss", "build.ps1", "Tests.cs", "Host.cs", "Uninstall.cs", "UninstallPlan.cs", "WslList.cs", "Processes.cs",
              "PortScan.cs", "ServiceWait.cs", "ProfileTask.cs", "Logs.cs", "make_art.py",
              "TrayApp.cs", "CardWriter.cs", "BootText.cs", "CardZip.cs", "TrayTests.cs", "tray.manifest.xml"):
        assert n in names, n


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: str(p.relative_to(REPO_ROOT)))
def test_sources_are_ascii_with_lf(path: Path):
    """LF like the rest of the repo (csc, ISCC and PowerShell 5.1 all read
    it), and ASCII, so no tool guesses an encoding."""
    data = path.read_bytes()
    assert b"\r" not in data, f"{path.name} has CR characters"
    data.decode("ascii")


def test_no_reserved_names():
    """AGENTS.md conventions 1 and 2, over the installer and its doc."""
    banned = re.compile(r"har[l]ey|ric[h]ard|orche[s]trator|yout[u]be|yt[-_]?d[l]p", re.I)
    for path in [*SOURCES, DOC]:
        text = path.read_text(encoding="utf-8")
        assert not banned.search(text), f"{path.name} names something the repo must not"


def test_pins_are_well_formed():
    p = _pins()
    assert re.fullmatch(r"[0-9a-f]{40}", p["DomovoiCommit"])
    for key in ("ProvisionSha256", "UbuntuSha256", "WslMsiSha256"):
        assert re.fullmatch(r"[0-9a-f]{64}", p[key]), key
    assert p["DomovoiRepoUrl"] == "https://github.com/coders-farm-official/domovoi"
    text = PINS.read_text(encoding="ascii")
    # provision.sh comes from the pinned commit, never a branch.
    assert '"https://raw.githubusercontent.com/coders-farm-official/domovoi/" + DomovoiCommit + "/scripts/linux/provision.sh"' in text
    assert p["UbuntuName"] == "ubuntu-26.04.1-wsl-amd64.wsl"


def _provision_bundled() -> bool:
    return re.search(r"^#define ProvisionBundled\s*$", PINS.read_text(encoding="ascii"), re.M) is not None


def test_provision_pin_is_the_file_setup_ships_or_fetches():
    """Bundled: the pin is this tree's scripts/linux/provision.sh, packed
    into Setup (and fetched from nowhere). Not bundled: the file at the
    pinned commit, downloaded."""
    s = SCRIPT.read_text(encoding="ascii")
    if not _provision_bundled():
        pytest.skip("provision.sh is fetched from the pinned commit (the next test)")
    assert _pins()["ProvisionSource"] == "..\\..\\scripts\\linux\\provision.sh"
    shipped = (WIN / "installer" / _pins()["ProvisionSource"].replace("\\", "/")).resolve()
    assert shipped == (REPO_ROOT / "scripts" / "linux" / "provision.sh").resolve()
    data = shipped.read_bytes()
    assert b"\r" not in data, "provision.sh must ship with LF endings"
    assert hashlib.sha256(data).hexdigest() == _pins()["ProvisionSha256"], "pins.iss ProvisionSha256 is not this tree's provision.sh"
    assert '#ifdef ProvisionBundled\nSource: "{#ProvisionSource}"; Flags: dontcopy\n#endif' in s.replace(
        "; provision.sh shipped inside Setup (pins.iss), extracted to {tmp} before\n; the downloads and handed to DomovoiHost by the helper's job step.\n", "")
    assert "ExtractTemporaryFile('provision.sh');" in s
    # The installer's fixes need these; the pinned commit alone may not have them.
    text = data.decode("utf-8")
    assert "\n  --stop-before STEP " in text and "start_diagnostics()" in text


def test_provision_pin_is_the_file_at_the_pinned_commit():
    if _provision_bundled():
        pytest.skip("provision.sh ships inside Setup (the test above)")
    commit = _pins()["DomovoiCommit"]
    git = shutil.which("git")
    if not git:
        pytest.skip("no git")
    proc = subprocess.run(
        [git, "-C", str(REPO_ROOT), "cat-file", "-p", f"{commit}:scripts/linux/provision.sh"],
        capture_output=True,
    )
    if proc.returncode != 0:
        pytest.skip(f"commit {commit[:7]} is not in this clone")
    # GitHub raw serves the blob as committed: these exact bytes.
    assert hashlib.sha256(proc.stdout).hexdigest() == _pins()["ProvisionSha256"]
    assert b"\r" not in proc.stdout, "provision.sh at the pinned commit must have LF endings"
    # What the installer relies on (the port gate before the start, and the
    # start-failure diagnostics in provision.log); the reason fb62fa4's
    # builds carried their own copy.
    text = proc.stdout.decode("utf-8")
    assert "\n  --stop-before STEP " in text and "start_diagnostics()" in text


def _git_bytes(*args: str) -> bytes | None:
    git = shutil.which("git")
    if not git:
        return None
    proc = subprocess.run([git, "-C", str(REPO_ROOT), *args], capture_output=True)
    return proc.stdout if proc.returncode == 0 else None


def _needed_files(script: str) -> set[str]:
    """The repository files a provision.sh reads from the checkout it
    clones: its helpers and units under scripts/linux, the locks, the
    compose file, the room image's Dockerfile, pyproject.toml and the doc
    that pins Ollama."""
    need = {m for m in re.findall(r"scripts/linux/(?!tests/)[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)?\.(?:sh|conf|service)", script)}
    m = re.search(r"^SHIPPED_UNITS=\(([^)]*)\)", script, re.M)
    for unit in (m.group(1).split() if m else []):
        need.add(f"scripts/linux/units/{unit}")
    for name in re.findall(r"^(?:NODEPS_)?LOCK_NAME=(\S+)$", script, re.M):
        need.add(name)
    for path in re.findall(r"\$CHECKOUT/((?:domovoi|docs)/[A-Za-z0-9_-][A-Za-z0-9_.-]*|pyproject\.toml)\b", script):
        need.add(path)
    need.discard("domovoi/.env")      # made by the env step, not shipped
    return need


def _missing_at(commit: str, script: str) -> list[str]:
    return sorted(p for p in _needed_files(script) if _git_bytes("cat-file", "-e", f"{commit}:{p}") is None)


def test_the_pins_move_together():
    """DomovoiCommit, ProvisionSha256 and the provision.sh Setup runs belong
    to each other (delta security review 2026-10-16, N9): the script Setup
    runs hashes to the pin, and every file that script reads from the
    checkout exists at the pinned commit (batch 11's provision.sh needs
    scripts/linux/units/journald-domovoi.conf, which rc1's 4d6b414 lacks).
    windows\\build.ps1 -Pin moves them in one go."""
    commit = _pins()["DomovoiCommit"]
    if _git_bytes("cat-file", "-e", f"{commit}^{{commit}}") is None:
        pytest.skip(f"commit {commit[:7]} is not in this clone")
    if _provision_bundled():
        script = (REPO_ROOT / "scripts" / "linux" / "provision.sh").read_bytes()
    else:
        script = _git_bytes("cat-file", "blob", f"{commit}:scripts/linux/provision.sh")
    assert script is not None
    assert hashlib.sha256(script).hexdigest() == _pins()["ProvisionSha256"]
    text = script.decode("utf-8")
    assert len(_needed_files(text)) >= 10, sorted(_needed_files(text))
    assert _missing_at(commit, text) == [], f"files provision.sh reads that {commit[:7]} lacks"


def test_a_bundled_script_ahead_of_its_commit_is_caught():
    """The rule above, on the pair that broke after batch 11: this tree's
    provision.sh with rc1's commit."""
    rc1 = "4d6b4147f7d99d84fd0fcac2fdcb769c164eec92"
    if _git_bytes("cat-file", "-e", f"{rc1}^{{commit}}") is None:
        pytest.skip("rc1's commit is not in this clone")
    tree = (REPO_ROOT / "scripts" / "linux" / "provision.sh").read_text(encoding="utf-8")
    assert "scripts/linux/units/journald-domovoi.conf" in _missing_at(rc1, tree)


def test_the_channel_is_stable_only_for_a_release():
    """Setup follows stable on a release build (the household gets releases
    only); a pin that isn't a release's commit follows main."""
    pins = _pins()
    assert pins["DomovoiChannel"] in ("stable", "main")
    if pins["DomovoiChannel"] != "stable":
        return
    commit = pins["DomovoiCommit"]
    tags = _git_bytes("tag", "--points-at", commit, "--list", "v[0-9]*")
    if tags is None or _git_bytes("cat-file", "-e", f"{commit}^{{commit}}") is None:
        pytest.skip(f"commit {commit[:7]} is not in this clone")
    assert tags.strip(), f"DomovoiChannel is stable, but no v* tag names {commit[:7]}"


def test_the_job_follows_the_channel():
    s = SCRIPT.read_text(encoding="ascii")
    assert "--ref {#DomovoiCommit} --track-branch {#DomovoiChannel} --lan-ip auto" in s
    assert '#if DomovoiChannel == "stable"' in s and "{#ChannelWords}" in s


def test_the_changes_page_leads_with_the_changes_and_ends_with_the_undo():
    """Owner feedback 2026-10-16: the changes first; the way to undo them
    last."""
    s = SCRIPT.read_text(encoding="ascii")
    body = s[s.index("function ConsentText: String;"):]
    body = body[: body.index("\nend;")]
    assert "S := '';\n  N := 1;" in body
    assert "undoes every change below" not in body
    last = [line.strip() for line in body.splitlines() if line.strip().startswith("S := S +")][-1]
    assert last == "S := S + 'You can undo all of this later from Settings > Apps > Installed apps > Domovoi.';"


requires_pin_tool = pytest.mark.skipif(
    sys.platform != "win32" or POWERSHELL is None or shutil.which("git") is None,
    reason="build.ps1 -Pin runs in Windows PowerShell, with git",
)


def _pin_tool(tmp_path: Path, *args: str) -> tuple[subprocess.CompletedProcess, Path]:
    copy = tmp_path / "pins.iss"
    copy.write_bytes(PINS.read_bytes())
    proc = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(BUILD),
         *args, "-PinOnly", "-PinsFile", str(copy)],
        capture_output=True, text=True, timeout=120,
    )
    return proc, copy


@requires_pin_tool
def test_the_pin_tool_reproduces_the_pins(tmp_path):
    """Moving the pins to the commit and channel they already name changes
    nothing: every pin in pins.iss is what build.ps1 -Pin derives from
    DomovoiCommit."""
    pins = _pins()
    if _git_bytes("cat-file", "-e", f"{pins['DomovoiCommit']}^{{commit}}") is None:
        pytest.skip("the pinned commit is not in this clone")
    proc, copy = _pin_tool(tmp_path, "-Pin", pins["DomovoiCommit"], "-Channel", pins["DomovoiChannel"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert copy.read_bytes() == PINS.read_bytes()


@requires_pin_tool
def test_the_pin_tool_pins_a_release_tag(tmp_path):
    rc1 = "4d6b4147f7d99d84fd0fcac2fdcb769c164eec92"
    if _git_bytes("rev-parse", "--verify", "--quiet", "refs/tags/v1.0.0-rc1") is None:
        pytest.skip("the v1.0.0-rc1 tag is not in this clone")
    proc, copy = _pin_tool(tmp_path, "-Pin", "v1.0.0-rc1")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    text = copy.read_text(encoding="ascii")
    assert f'#define DomovoiCommit "{rc1}"' in text
    assert '#define DomovoiChannel "stable"' in text
    blob = _git_bytes("cat-file", "blob", f"{rc1}:scripts/linux/provision.sh")
    assert f'#define ProvisionSha256 "{hashlib.sha256(blob).hexdigest()}"' in text
    assert "\n; #define ProvisionBundled\n" in text and "\n#define DashboardTabRoutes\n" in text
    # rc1's dashboard is from before the first-run welcome.
    assert "\n; #define DashboardWelcome\n" in text
    # rc1's provision.sh always pulls the AI models: no AI question.
    assert "\n; #define ProvisionAiChoice\n" in text
    assert b"\r" not in copy.read_bytes()


@requires_pin_tool
def test_the_pin_tool_refuses_a_branch_and_a_stable_non_release(tmp_path):
    proc, copy = _pin_tool(tmp_path, "-Pin", "main")
    assert proc.returncode != 0 and "never a branch" in proc.stdout + proc.stderr
    assert copy.read_bytes() == PINS.read_bytes()
    pinned = _pins()["DomovoiCommit"]
    if _git_bytes("cat-file", "-e", f"{pinned}^{{commit}}") is None:
        pytest.skip("the pinned commit is not in this clone")
    if (_git_bytes("tag", "--points-at", pinned, "--list", "v[0-9]*") or b"").strip():
        pytest.skip("the pinned commit is a release")
    proc, copy = _pin_tool(tmp_path, "-Pin", pinned, "-Channel", "stable")
    assert proc.returncode != 0 and "is not a release" in proc.stdout + proc.stderr
    assert copy.read_bytes() == PINS.read_bytes()


@requires_pin_tool
def test_the_pin_tool_fails_without_origin_main(tmp_path):
    """rc2 review C9: a clone with no origin/main can't tell whether the
    commit is on main's history, so it refuses rather than skip the check."""
    repo = tmp_path / "repo"
    (repo / "windows" / "installer").mkdir(parents=True)
    (repo / "windows" / "build.ps1").write_bytes(BUILD.read_bytes())
    (repo / "windows" / "installer" / "pins.iss").write_bytes(PINS.read_bytes())
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "x"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, env=env, capture_output=True)
    sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, env=env,
                         capture_output=True, text=True).stdout.strip()
    proc = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
         str(repo / "windows" / "build.ps1"), "-Pin", sha, "-Channel", "main", "-PinOnly"],
        capture_output=True, text=True, timeout=120, env=env,
    )
    assert proc.returncode != 0 and "has no origin/main" in proc.stdout + proc.stderr
    assert (repo / "windows" / "installer" / "pins.iss").read_bytes() == PINS.read_bytes()


def test_every_download_estimate_agrees():
    """Setup's pages, the helper's no-internet message and the doc give the
    same "about X-Y GB" for what an install downloads."""
    found = []
    for path in (SCRIPT, WIN / "helper" / "Preflight.cs", DOC):
        found += [(path.name, m) for m in re.findall(r"(\d+(?:\.\d+)?-\d+(?:\.\d+)? GB)", path.read_text(encoding="utf-8"))]
    assert len(found) >= 5, found
    assert len({m for _, m in found}) == 1, found


def test_windows_10_gets_plain_words():
    """MinVersion stops Setup before any of its code, with Inno's
    WindowsVersionNotSupported message: ours says what is needed and what a
    Windows 10 PC can still do."""
    s = SCRIPT.read_text(encoding="ascii")
    assert "\nMinVersion=10.0.22621\n" in s.replace("\r\n", "\n")
    messages = s[s.index("\n[Messages]") : s.index("\n[Code]")]
    said = messages.split("\nWindowsVersionNotSupported=", 1)[1].splitlines()[0]
    assert "Windows 11 version 22H2 or later" in said
    assert "Windows 10 PC can still be a room" in said


def test_the_script_uses_the_pins_and_the_ports():
    s = SCRIPT.read_text(encoding="ascii")
    for key in ("ProvisionUrl", "ProvisionSha256", "UbuntuUrl", "UbuntuSha256", "WslMsiUrl", "WslMsiSha256", "DomovoiCommit"):
        assert "{#" + key + "}" in s, key
    assert '#include "pins.iss"' in s
    # The dashboard the finish page opens: 127.0.0.1, the AGENTS.md port,
    # with this build's mark so an old cache-first service worker can't
    # answer it from its cache (owner fixes 2026-10-12, item 5), and the
    # page as a hash route (Settings > Configuration with the first-run
    # admin setup, or Settings for a dashboard without tab addresses).
    assert "DashboardUrl = 'http://127.0.0.1:6369'" in s
    assert "OpenUrl = 'http://127.0.0.1:6369/?installed={#Copy(DomovoiCommit, 1, 7)}-{#BuildStamp}#{#DashboardRoute}'" in s
    assert '#ifdef DashboardTabRoutes\n  #define DashboardRoute "settings/configuration/setup"\n#else\n  #define DashboardRoute "settings"\n#endif' in s
    assert "ShellExecAsOriginalUser('open', OpenUrl," in s and "ShellExecAsOriginalUser('open', DashboardUrl," not in s
    assert "PrivilegesRequired=admin" in s and "ArchitecturesAllowed=x64os" in s and "MinVersion=10.0.22621" in s


def _tab_routes_pinned() -> bool:
    return bool(re.search(r"^#define DashboardTabRoutes\s*$", PINS.read_text(encoding="ascii"), re.M))


_SETUP_ROUTE = re.compile(r"^const SETUP_ROUTE = '([^']*)';", re.M)


def _build_setup_routes() -> list[str]:
    """The SETUP_ROUTE spellings build.ps1 -Pin accepts."""
    m = re.search(r"^\s*\$setupRoutes = @\(([^)]*)\)", BUILD.read_text(encoding="ascii"), re.M)
    assert m, "build.ps1 has no $setupRoutes list"
    return re.findall(r"'([^']+)'", m.group(1))


def test_the_pin_tool_knows_the_dashboards_setup_route():
    """Docs v1 audit (2026-10-21): build.ps1 looked for the exact text
    'settings/configuration/setup', so after Settings' regroup renamed it
    to settings/advanced/setup a -Pin v1.0.0 would have turned the tab
    addresses off. The routes it accepts include today's, and the address
    Setup opens is one the dashboard still resolves to that tab: SETUP_ROUTE
    itself, or the same tab by one of its old names (settings.jsx aliases)."""
    jsx = (REPO_ROOT / "web" / "static" / "components.jsx").read_text(encoding="utf-8")
    m = _SETUP_ROUTE.search(jsx)
    assert m, "components.jsx has no SETUP_ROUTE"
    route = m.group(1)
    assert route in _build_setup_routes(), f"build.ps1 -Pin doesn't know SETUP_ROUTE {route!r}"
    s = SCRIPT.read_text(encoding="ascii")
    opened = re.search(r'#ifdef DashboardTabRoutes\n  #define DashboardRoute "([^"]+)"', s).group(1)
    assert opened in _build_setup_routes()
    page, tab, marker = opened.split("/")
    want_page, want_tab, want_marker = route.split("/")
    assert (page, marker) == (want_page, want_marker)
    if tab != want_tab:
        settings = (REPO_ROOT / "web" / "static" / "settings.jsx").read_text(encoding="utf-8")
        sec = re.search(r"\{ id: '" + re.escape(want_tab) + r"', label: '[^']*', aliases: \[([^\]]*)\]", settings)
        assert sec and f"'{tab}'" in sec.group(1), (
            f"Setup opens #{opened}, but {tab!r} is no longer an old name of Settings' {want_tab!r} tab")


def test_the_tab_routes_pin_matches_the_pinned_commit():
    """"Open Domovoi" goes to the first-run admin setup only when the
    dashboard at the pinned commit has the tab addresses (SETUP_ROUTE, from
    wf/settings-deeplinks, under either spelling build.ps1 accepts); an
    older one would land on Home, so it gets #settings. Owner, 2026-10-12:
    the link must land somewhere sensible until the addresses are on main."""
    commit = _pins()["DomovoiCommit"]
    git = shutil.which("git")
    if not git:
        pytest.skip("no git")
    proc = subprocess.run(
        [git, "-C", str(REPO_ROOT), "cat-file", "-p", f"{commit}:web/static/components.jsx"],
        capture_output=True,
    )
    if proc.returncode != 0:
        pytest.skip(f"commit {commit[:7]} is not in this clone")
    m = _SETUP_ROUTE.search(proc.stdout.decode("utf-8"))
    has_routes = bool(m)
    if m:
        assert m.group(1) in _build_setup_routes(), f"build.ps1 -Pin would refuse {commit[:7]}'s SETUP_ROUTE"
    assert _tab_routes_pinned() == has_routes, (
        f"pins.iss DashboardTabRoutes is {'on' if _tab_routes_pinned() else 'off'}, but the dashboard at "
        f"{commit[:7]} {'has' if has_routes else 'does not have'} the tab addresses")


def _ai_choice_pinned() -> bool:
    return bool(re.search(r"^#define ProvisionAiChoice\s*$", PINS.read_text(encoding="ascii"), re.M))


def _takes_ai_choice(script: str) -> bool:
    # ProvisionScript.SupportsAiChoice and build.ps1 -Pin look for the same.
    return "\n  --ai-models " in script and "\n  --no-ai-models " in script


def test_setup_asks_the_ai_question():
    """Docs v1 audit (2026-10-21): pins.iss had ProvisionAiChoice commented
    out, so a Setup built from main never asked "Include AI chat and
    questions?" although README, the FAQ and the release notes say it does.
    The pin is on (the test below holds it to the script Setup runs)."""
    text = PINS.read_text(encoding="ascii")
    assert re.search(r"^#define ProvisionAiChoice[ \t]*$", text, re.M), (
        "pins.iss must define ProvisionAiChoice (uncommented): Setup asks whether to include AI")
    assert not re.search(r"^;\s*#define ProvisionAiChoice", text, re.M)


def test_the_ai_question_pin_matches_the_script_setup_runs():
    """Review round 1 (2026-10-21), the pins trap: a provision.sh without
    --no-ai-models (606829c) would take a No only to fail after the
    account, the firewall rules and the Ubuntu download. Setup asks the
    question only when the script it runs takes the answer."""
    if _provision_bundled():
        script = (REPO_ROOT / "scripts" / "linux" / "provision.sh").read_bytes()
    else:
        commit = _pins()["DomovoiCommit"]
        script = _git_bytes("cat-file", "blob", f"{commit}:scripts/linux/provision.sh")
        if script is None:
            pytest.skip(f"commit {commit[:7]} is not in this clone")
    has = _takes_ai_choice(script.decode("utf-8"))
    assert _ai_choice_pinned() == has, (
        f"pins.iss ProvisionAiChoice is {'on' if _ai_choice_pinned() else 'off'}, but the provision.sh Setup runs "
        f"{'takes' if has else 'does not take'} --ai-models / --no-ai-models")


def test_the_ai_question_lives_behind_the_pin():
    """Without ProvisionAiChoice: no page, Yes, and no AI line in the ready
    memo (Setup as it was before the question); /ai=no is refused at once."""
    s = SCRIPT.read_text(encoding="ascii")
    assert s.count("CreateAiPage(") == 2  # the procedure and its one call
    assert "#ifdef ProvisionAiChoice\n  CreateAiPage(MemPage.ID);\n  ConsentPage := CreateOutputMsgMemoPage(AiPage.ID," in s
    assert "#else\n  ConsentPage := CreateOutputMsgMemoPage(MemPage.ID," in s
    body = s[s.index("function AiAnswer: String;"):]
    body = body[: body.index("\nend;")]
    assert "#ifdef ProvisionAiChoice\n  if RadioAiNo.Checked then" in body and "#else\n  Result := 'yes';\n#endif" in body
    saved = s[s.index("procedure ReadSavedAi;"):]
    saved = saved[: saved.index("\nend;")]
    assert saved.index("#ifdef ProvisionAiChoice") < saved.index("'saved-ai'") < saved.index("#endif")
    start = s[s.index("function InitializeSetup: Boolean;"):]
    start = start[: start.index("\nend;")]
    assert "#ifndef ProvisionAiChoice" in start and "/ai=no can''t be done" in start
    # Every other use of the page's controls is inside the procedures above
    # or under the define (ISCC compiles both ways: test_setup_compiles_*).
    assert "#ifdef ProvisionAiChoice\n  if CurPageID = AiPage.ID then" in s


def test_a_rerun_starts_at_the_saved_answer_and_records_the_result():
    """Review round 1 (2026-10-21): on a re-run the saved answer wins (the
    helper's saved-ai, after the preflight; /ai= over it); prepare gets keep
    for an untouched Yes from the record alone; the last page and the
    record follow what provision.sh reported."""
    s = SCRIPT.read_text(encoding="ascii")
    pre = s[s.index("function RunPreflight: Boolean;"):]
    pre = pre[: pre.index("\nend;")]
    assert "PreflightDone := True;\n  ReadSavedAi;" in pre
    saved = s[s.index("procedure ReadSavedAi;"):]
    saved = saved[: saved.index("\nend;")]
    assert "if ExpandConstant('{param:ai|}') <> '' then\n    Exit;" in saved
    assert "if AiSavedDefault = 'no' then\n    RadioAiNo.Checked := True" in saved
    assert "' --ai ' + AiPrepareArg + '" in s and "' /ai=' + AiPrepareArg +" in s
    assert "' --ai ' + AiAnswer" not in s
    assert "AiReported := KvValue(Lines, 'ai');" in s and "RunHelper(AppHelper, 'record-ai'," in s
    models = s[s.index("function ModelsText("):]
    models = models[: models.index("\nend;")]
    assert "if AiOutcome = 'no' then" in models and "AiAnswer" not in models


ISCC = [
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
    Path(os.environ.get("ProgramFiles(x86)", "")) / "Inno Setup 6" / "ISCC.exe",
]


def _iscc() -> Path | None:
    return next((p for p in ISCC if p.is_file()), None)


@pytest.mark.skipif(sys.platform != "win32" or _iscc() is None, reason="needs Inno Setup 6's ISCC.exe")
@pytest.mark.parametrize("ai_choice", [False, True], ids=["without-ProvisionAiChoice", "with-ProvisionAiChoice"])
def test_setup_compiles_with_and_without_the_ai_question(tmp_path, ai_choice):
    if not all((WIN / "build" / "bin" / n).is_file() for n in ("DomovoiHost.exe", "DomovoiSetupHelper.exe", "DomovoiTray.exe")):
        pytest.skip("run windows\\build.ps1 first (ISCC packs its exes)")
    args = [str(_iscc()), "/Q", f"/O{tmp_path}", "/FDomovoiSetup"]
    if ai_choice and not _ai_choice_pinned():
        args.append("/DProvisionAiChoice")
    if not ai_choice and _ai_choice_pinned():
        pytest.skip("pins.iss defines ProvisionAiChoice; ISCC can't undefine it from the command line")
    proc = subprocess.run([*args, str(SCRIPT)], capture_output=True, text=True, timeout=600)
    assert proc.returncode == 0, proc.stdout[-4000:] + proc.stderr[-4000:]
    assert (tmp_path / "DomovoiSetup.exe").is_file()


@pytest.mark.skipif(sys.platform != "win32" or _iscc() is None, reason="needs Inno Setup 6's ISCC.exe")
def test_setup_compiles_with_the_welcome_steps(tmp_path):
    """The DashboardWelcome blocks nest inside FinishSteps' other #ifdefs:
    compiled with the pin on, so the next -Pin past the welcome can't be
    the first build to find out they don't."""
    if not all((WIN / "build" / "bin" / n).is_file() for n in ("DomovoiHost.exe", "DomovoiSetupHelper.exe", "DomovoiTray.exe")):
        pytest.skip("run windows\\build.ps1 first (ISCC packs its exes)")
    args = [str(_iscc()), "/Q", f"/O{tmp_path}", "/FDomovoiSetup"]
    if not _welcome_pinned():
        args.append("/DDashboardWelcome")
    proc = subprocess.run([*args, str(SCRIPT)], capture_output=True, text=True, timeout=600)
    assert proc.returncode == 0, proc.stdout[-4000:] + proc.stderr[-4000:]
    assert (tmp_path / "DomovoiSetup.exe").is_file()


def _finish_section() -> str:
    s = SCRIPT.read_text(encoding="ascii")
    return s[s.index("{ -- the finish page"):s.index("{ -- the install (after the files are copied)")]


def test_the_finish_page_walks_through_the_admin_account_by_the_dashboards_labels():
    """Owner, 2026-10-12: the last page says exactly what to do on the page
    it opens. The labels are the dashboard's own (web/static/components.jsx
    LoginModal, settings.jsx AdminSection; the dashboard's
    test_web_settings_routes.py holds it to them)."""
    f = _finish_section()
    steps = f[f.index("function FinishSteps"):f.index("function GpuNames")]
    for label in ('"first-run admin setup"', '"set up admin"', '"setup code"', '"confirm password"',
                  '"set password"', "at least 10 characters", "Admin box", "Settings > Advanced",
                  "the Configuration tab"):
        assert label in steps, label
    # "the Configuration tab" is the fallback for a dashboard from before the
    # tab addresses, whose last tab had that name; with them it is Advanced.
    routed = steps[steps.index("#ifdef DashboardTabRoutes"):]
    routed = routed[:routed.index("#else")]
    assert "Settings > Advanced" in routed and "Configuration" not in routed
    assert "CodeHint.Caption := FinishSteps;" in f
    # "It copies the code": Open Domovoi does, before it opens the page.
    click = f[f.index("procedure OpenDomovoiClick"):]
    click = click[: click.index("\nend;")]
    assert click.index("CopyCodeClick(Sender);") < click.index("ShellExecAsOriginalUser('open', OpenUrl,")
    assert "shown only here; it works for 24 hours" in f


def _welcome_pinned() -> bool:
    return bool(re.search(r"^#define DashboardWelcome\s*$", PINS.read_text(encoding="ascii"), re.M))


def _welcome_steps() -> tuple[str, str]:
    """FinishSteps' two DashboardWelcome blocks: step 1, and step 3."""
    f = _finish_section()
    steps = f[f.index("function FinishSteps"):f.index("function GpuNames")]
    first = steps[steps.index("#ifdef DashboardWelcome"):]
    first = first[:first.index("#else")]
    last = steps[steps.rindex("#ifdef DashboardWelcome"):]
    last = last[:last.index("#endif")]
    assert first != last
    return first, last


def test_the_finish_page_walks_through_the_welcome_by_its_own_words():
    """Owner, 2026-11-04: Setup's "Open Domovoi" lands on the first-run
    welcome too. With a dashboard that has it (pins.iss DashboardWelcome),
    the steps name the welcome's words, and every quoted one is the
    dashboard's own (web/static/components.jsx, where the welcome's tests
    hold them), so renaming one there fails here."""
    first, last = _welcome_steps()
    jsx = (REPO_ROOT / "web" / "static" / "components.jsx").read_text(encoding="utf-8")
    assert "Welcome to Domovoi!" in first and '"set up admin"' in first
    assert "first-run admin setup" not in first and "Configuration" not in first
    for words in ("You''re all set!", "household token", "Keep this one", "Want an easier one?",
                  "not your admin password"):
        assert words in last, words
    for words in ("Welcome to Domovoi!", "You’re all set!", "Keep this one", "Want an easier one?",
                  "This is not your admin password.", ">set up admin<", "'set password'",
                  "<label>setup code</label>", "<label>confirm password</label>"):
        assert words in jsx + (REPO_ROOT / "web" / "static" / "settings.jsx").read_text(encoding="utf-8"), words


def test_the_welcome_pin_matches_the_pinned_commit():
    """DashboardWelcome is on only when the dashboard at the pinned commit
    has the welcome (build.ps1 -Pin looks for the same line): an older one
    opens the admin setup dialog, and the steps must say that instead."""
    commit = _pins()["DomovoiCommit"]
    git = shutil.which("git")
    if not git:
        pytest.skip("no git")
    proc = subprocess.run(
        [git, "-C", str(REPO_ROOT), "cat-file", "-p", f"{commit}:web/static/components.jsx"],
        capture_output=True,
    )
    if proc.returncode != 0:
        pytest.skip(f"commit {commit[:7]} is not in this clone")
    has = bool(re.search(r"^const FirstRunWelcome = ", proc.stdout.decode("utf-8"), re.M))
    assert _welcome_pinned() == has, (
        f"pins.iss DashboardWelcome is {'on' if _welcome_pinned() else 'off'}, but the dashboard at "
        f"{commit[:7]} {'has' if has else 'does not have'} the first-run welcome")
    # The line build.ps1 -Pin looks for is the one the dashboard has today.
    today = (REPO_ROOT / "web" / "static" / "components.jsx").read_text(encoding="utf-8")
    assert re.search(r"^const FirstRunWelcome = ", today, re.M)
    assert '"(?m)^const FirstRunWelcome = "' in BUILD.read_text(encoding="ascii")


# Windows' own Settings app, which the installer's words also name.
_WINDOWS_SETTINGS = {"Apps", "System", "User"}


def test_the_windows_side_names_only_settings_the_dashboard_has():
    """Docs v1 audit (2026-10-21): the tray's card wizard said "Open Settings
    > Satellites", the consent page "Settings > Configuration > Version":
    names Settings' regroup of 2026-10-21 retired. Every "Settings > X" in
    windows/ is a tab or group the dashboard has now (settings.jsx), or
    Windows' own Settings app; every #settings/... link is a tab's own
    address (Setup's DashboardRoute keeps its first spelling on purpose:
    test_the_pin_tool_knows_the_dashboards_setup_route)."""
    settings = (REPO_ROOT / "web" / "static" / "settings.jsx").read_text(encoding="utf-8")
    labels = re.findall(r"\{ id: '([a-z-]+)', label: '([^']+)'", settings)
    assert len(labels) >= 15, labels
    first_words = {label.split()[0] for _, label in labels}
    ids = {i for i, _ in labels}
    for word in ("Rooms", "Models", "Internet", "Advanced", "About"):
        assert word in first_words, word
    bad = []
    for path in SOURCES:
        text = path.read_text(encoding="ascii")
        for m in re.finditer(r"Settings > ([A-Za-z]+)", text):
            if m.group(1) not in first_words | _WINDOWS_SETTINGS:
                bad.append(f"{path.name}: {m.group(0)}")
        for m in re.finditer(r"#settings/([a-z-]+)", text):
            if m.group(1) not in ids and not (path.name in {"DomovoiSetup.iss", "pins.iss", "build.ps1"} and m.group(1) == "configuration"):
                bad.append(f"{path.name}: {m.group(0)}")
    assert bad == []


def test_the_finish_page_does_not_say_satellites_need_a_fixed_address():
    """Satellites look for the server again when its address changes (name,
    last address, then a sweep: satellite/discovery.py), so the last page
    offers the DHCP reservation as a choice, not a warning."""
    s = SCRIPT.read_text(encoding="ascii")
    assert "satellites lose Domovoi" not in s
    assert "rooms look for Domovoi again by themselves" in s and "DHCP reservation for ' + LanMac + '" in s


def test_the_finish_page_claims_no_graphics_card_setup_did_not_find():
    """The first install said "AI models run on: NVIDIA ..., NVIDIA ..."
    while the core reported no GPUs. The line now says what runs where from
    what Setup found, and never more: speech recognition is always on the
    processor (provision.sh writes WHISPER_DEVICE=cpu), and an unknown
    answer names no card."""
    f = _finish_section()
    assert "AI models run on" not in f
    models = f[f.index("function ModelsText"):]
    models = models[: models.index("\nend;")]
    assert "Speech recognition runs on the processor." in models
    assert "No NVIDIA graphics card found: chat, voice-command and speech recognition models all run on the processor." in models
    assert "Setup could not check for an NVIDIA graphics card" in models
    assert "ModelsText(GpuRaw, TierText)" in f
    prov = (REPO_ROOT / "scripts" / "linux" / "provision.sh").read_text(encoding="utf-8")
    assert 'echo "WHISPER_DEVICE=cpu"' in prov


def test_uninstall_messages_are_plain_words():
    """Owner, 2026-10-12: "a one-time startup task, DomovoiRemoveProfile,
    deletes it ... (error 32)" was too technical for the final dialog. The
    dialogs show the helper's notice_*= lines (UninstallMessages, unit
    tested in Tests.cs); the technical lines stay in the list of steps and
    the log."""
    s = SCRIPT.read_text(encoding="ascii")
    body = s[s.index("procedure CurUninstallStepChanged"):]
    for key in ("notice_restart", "notice_left", "notice_still"):
        assert f"KvValue(UninstLines, '{key}')" in body, key
    assert "JoinLines(Left" not in body and "JoinLines(AtRestart" not in body
    assert "DomovoiRemoveProfile" not in body and "there is nothing for you to do:" not in body
    helper = (WIN / "helper" / "Uninstall.cs").read_text(encoding="ascii")
    for key in ("notice_restart", "notice_left", "notice_still", "leftover_plain", "restart_plain"):
        assert f'o.Kv("{key}"' in helper, key
    # The list of steps still shows the details.
    assert "AddDetail('At the next restart: '" in s and "AddDetail('Left over: '" in s


def test_the_current_service_worker_takes_over_at_once():
    """Item 5: a browser with an older dashboard worker gets the current one
    as soon as it opens a page the old cache can't answer."""
    sw = (REPO_ROOT / "web" / "static" / "sw.js").read_text(encoding="utf-8")
    assert "self.skipWaiting()" in sw and "self.clients.claim()" in sw
    assert "shellNetworkFirst" in sw


def _ico_sizes(data: bytes) -> list[int]:
    import struct

    reserved, kind, count = struct.unpack_from("<HHH", data, 0)
    assert (reserved, kind) == (0, 1)
    sizes = []
    for i in range(count):
        w, h = struct.unpack_from("<BB", data, 6 + 16 * i)
        assert w == h
        sizes.append(w or 256)
    return sizes


def _png_size(data: bytes) -> tuple[int, int]:
    import struct

    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


def test_the_artwork_is_domovois_and_complete():
    """Item 1: Setup, the uninstaller and Installed apps carry Domovoi's
    icon (16-256 px), and the wizard its pictures at every size Inno Setup
    6.6+ uses; all made by make_art.py, which the script and build use."""
    s = SCRIPT.read_text(encoding="ascii")
    assert "SetupIconFile=art\\domovoi.ico" in s
    assert "UninstallDisplayIcon={app}\\domovoi.ico" in s
    assert 'Source: "art\\domovoi.ico"; DestDir: "{app}"' in s
    assert _ico_sizes((ART / "domovoi.ico").read_bytes()) == [16, 20, 24, 32, 40, 48, 64, 96, 128, 256]
    wizard = [(202, 386), (269, 515), (336, 643), (403, 772), (430, 824), (498, 953), (534, 1022)]
    small = [58, 77, 97, 116, 124, 143, 159]
    assert "WizardImageFile=" + ",".join(f"art\\wizard-{w}x{h}.png" for w, h in wizard) in s
    assert "WizardSmallImageFile=" + ",".join(f"art\\small-{n}.png" for n in small) in s
    for w, h in wizard:
        assert _png_size((ART / f"wizard-{w}x{h}.png").read_bytes()) == (w, h)
    for n in small:
        assert _png_size((ART / f"small-{n}.png").read_bytes()) == (n, n)
    made = {p.name for p in ART.iterdir() if p.suffix in (".png", ".ico")}
    assert made == {"domovoi.ico", *(f"wizard-{w}x{h}.png" for w, h in wizard), *(f"small-{n}.png" for n in small)}
    assert "installer\\art\\domovoi.ico" in BUILD.read_text(encoding="ascii")


def test_the_artwork_is_what_make_art_makes():
    """No hand-edited binaries: the files are make_art.py's output from
    docs/assets/domovoi-icon.png (compared pixel for pixel), with the Pillow
    version requirements.txt pins."""
    pil = pytest.importorskip("PIL")
    pinned = re.search(r"^pillow==(\S+)", (ART / "requirements.txt").read_text(encoding="utf-8"), re.M).group(1)
    if pil.__version__ != pinned:
        pytest.skip(f"make_art.py needs Pillow {pinned}, this venv has {pil.__version__}")
    proc = subprocess.run([sys.executable, str(ART / "make_art.py"), "--check"], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_the_doc_names_every_machine_change():
    doc = DOC.read_text(encoding="utf-8")
    for needle in (
        "domovoi-svc", "DomovoiHost", "C:\\ProgramData\\Domovoi", "C:\\Program Files\\Domovoi",
        "Domovoi-Dashboard-6369", "SeServiceLogonRight", ".wslconfig", "C:\\Users\\Public\\Domovoi",
        "SpecialAccounts\\UserList", "trust boundary", "DHCP reservation", "HKLM\\SOFTWARE\\Domovoi",
        "Smart App Control", "VerifiedAndReputablePolicyState", "Windows protected your PC", "More info", "Run anyway",
        "every WSL VM on the PC", "Domovoi-kept-", "The **third** run",
        "Copy logs", "Documents\\Domovoi logs", "DomovoiRemoveProfile", "wsl --shutdown", "as `domovoi-svc`",
        "?installed=", "--stop-before", "#settings/configuration/setup", "DashboardTabRoutes",
        "first-run admin setup", "set up admin", "set password",
        "DomovoiTray.exe", "The tray icon", "Prepare a room's SD card", "Keep this PC awake",
    ):
        assert needle in doc, needle


def test_nothing_promises_a_signature():
    """Code signing is on hold (owner, 2026-10-11): no "signed helper",
    "signed installer" or "signed binaries" anywhere in the installer or its
    doc ("unsigned" is fine)."""
    claim = re.compile(r"(?<![A-Za-z])signed (helper|installer|binar|exe|setup|build)", re.I)
    for path in [*SOURCES, DOC]:
        text = path.read_text(encoding="utf-8")
        assert not claim.search(text), f"{path.name}: {claim.search(text).group(0)!r}"


def test_smart_app_control_is_checked_before_anything_else():
    s = SCRIPT.read_text(encoding="ascii")
    init = s[s.index("function InitializeSetup"):]
    init = init[: init.index("\nend;")]
    assert "VerifiedAndReputablePolicyState" in init and "(Sac = 1)" in init
    assert init.index("VerifiedAndReputablePolicyState") < init.index("ExtractTemporaryFile")


def test_uninstall_aborts_unless_the_helper_finished():
    """Review finding 1: any non-zero exit of the helper's uninstall stops
    Inno before it deletes the program and the Apps entry."""
    s = SCRIPT.read_text(encoding="ascii")
    body = s[s.index("procedure CurUninstallStepChanged"):]
    # The files go (Exit) only when Done: exit 0 or 4, the trays ended again.
    assert "if Code = 0 then\n    begin\n      StopTraysBeforeRemoval;\n      Done := True;\n    end" in body
    assert body.count("Done := True;") == 2
    assert body.rstrip().endswith("  if Done then\n    Exit;\n  Abort;\nend;")


def test_uninstall_shows_its_steps_and_no_dead_advice():
    """Items 7 and 9: the uninstaller follows the helper's progress lines as
    they come (ExecAndLogOutput), and never tells the user to run an
    uninstaller that has already removed itself."""
    s = SCRIPT.read_text(encoding="ascii")
    body = s[s.index("procedure CurUninstallStepChanged"):]
    # S3-4: the verb is 'uninstall', with --keep-data unless the owner chose
    # to remove everything; it still runs through ExecAndLogOutput.
    assert "Params := 'uninstall --keep-data'" in body and "Params := 'uninstall';" in body
    assert "ExecAndLogOutput(HelperExe, Params," in body and "@UninstallOutput" in body
    assert "ExecAndCaptureOutput(HelperExe, 'uninstall'" not in s
    assert "'progress='" in s and "ProgressBar.Position" in s
    four = body[body.index("if Code = 4 then"):body.index("if Code = 3 then")]
    assert "again" not in four, four
    for src in (WIN / "helper" / "Uninstall.cs", WIN / "common" / "UninstallPlan.cs"):
        text = src.read_text(encoding="ascii")
        assert "run the uninstaller again" not in text and "then run the uninstaller" not in text, src.name


def test_every_error_offers_copy_logs():
    """Item 4: the install's error dialogs, the finish page after a
    failure, and the uninstaller's messages."""
    s = SCRIPT.read_text(encoding="ascii")
    assert s.count("['Retry', 'Copy logs', 'Stop Setup']") == 1 and s.count("RetryOrStop(") >= 3
    assert "CopyLogsButton.Caption := 'Copy logs'" in s
    assert "['OK', 'Copy logs']" in s
    assert "TaskDialogMsgBox(Title + ': it did not work'" not in s
    assert s.count("copy-logs --kind ") == 1


def test_copy_logs_never_opens_a_folder_elevated():
    """Review of 2026-10-12, item 1: the elevated uninstaller only names the
    folder; Setup opens it as the original user, and only a real folder
    (not a link), with a trailing backslash."""
    s = SCRIPT.read_text(encoding="ascii")
    body = s[s.index("procedure CopyLogs"):]
    body = body[: body.index("\nend;")]
    assert "ShellExec(" not in body.replace("ShellExecAsOriginalUser(", "")
    assert "if not IsUninstaller and IsPlainDir(Folder) then" in body
    assert "ShellExecAsOriginalUser('open', AddBackslash(Folder)," in body
    assert "((A and $400) = 0)" in s  # IsPlainDir: no reparse point


def test_setup_installs_starts_and_removes_the_tray():
    """The tray icon (owner, 2026-10-17: Setup is the main way it arrives):
    installed with the program, started at every account's sign-in by one
    machine-wide Run value the uninstaller removes, started for the person
    running Setup once the install worked (as them, not elevated), and
    stopped, every account's, before Setup replaces it or the uninstaller
    removes Domovoi."""
    s = SCRIPT.read_text(encoding="ascii")
    assert r'Source: "..\build\bin\DomovoiTray.exe"; DestDir: "{app}"; Flags: ignoreversion' in s
    run = [line for line in s.splitlines() if 'ValueName: "DomovoiTray"' in line]
    assert len(run) == 1 and run[0].startswith(r'Root: HKLM; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"')
    assert r'""{app}\DomovoiTray.exe"" --autostart' in run[0] and "Flags: uninsdeletevalue" in run[0]
    stop = s[s.index("procedure StopTrays;"):]
    stop = stop[: stop.index("\nend;")]
    assert r"ExpandConstant('{sys}\taskkill.exe'), '/F /IM DomovoiTray.exe'" in stop
    start = s[s.index("procedure StartTray;"):]
    start = start[: start.index("\nend;")]
    assert r"ExecAsOriginalUser(ExpandConstant('{app}\DomovoiTray.exe')" in start
    assert "InstallOk := MachineSetup;\n    if InstallOk and not UpdateMode then\n      StartTray;" in s
    prep = s[s.index("function PrepareToInstall"):]
    prep = prep[: prep.index("\nend;")]
    assert prep.index("'host-stop'") < prep.index("StopTrays;")
    un = s[s.index("procedure CurUninstallStepChanged"):]
    assert un.index("StopTrays;") < un.index("ExecAndLogOutput(HelperExe, Params,")
    assert r"RegDeleteKeyIncludingSubkeys(HKCU, 'Software\Domovoi\Tray')" in un
    assert r'Name: "{autoprograms}\Domovoi"; Filename: "{app}\DomovoiTray.exe"; Parameters: "--open"' in s
    assert "DomovoiTray.exe" in BUILD.read_text(encoding="ascii")


def test_uninstall_keeps_the_tray_from_coming_back():
    """2026-12-09 VM test: a keep-data uninstall about 2 minutes after a
    restart ended the trays, then Windows' delayed sign-in start brought one
    back a second later, which held DomovoiTray.exe and kept the program
    folder ("Failed to delete the file; it may be in use (5)"). The
    uninstaller now removes the tray's sign-in start (this install's only;
    no other Run value) before it ends the trays, ends them again right
    before the files go (waiting while one still exits), retries the tray's
    file after, and puts the sign-in start back when it stops short. A tray
    of Setup's started at sign-in with its machine-wide value gone quits
    and registers nothing (unit-tested: Startup.SetupCopyOrphaned)."""
    s = SCRIPT.read_text(encoding="ascii")
    assert r"TrayRunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';" in s and "TrayRunName = 'DomovoiTray';" in s
    remove = _pascal_block(s, "function RemoveTrayRunValue(")
    # Only a value that starts this install's tray is removed.
    assert remove.index(r"if Pos(Lowercase(ExpandConstant('{app}\DomovoiTray.exe')), Lowercase(V)) = 0 then") \
        < remove.index("as it is: it isn''t this install''s tray") < remove.index("RegDeleteValue(Root, TrayRunKey, TrayRunName)")
    assert "RegDeleteValue(" in remove and remove.count("RegDeleteValue(") == 1
    runs = _pascal_block(s, "procedure RemoveTrayRuns;")
    assert "RemoveTrayRunValue(HKLM, 'HKLM');" in runs and "RemoveTrayRunValue(HKCU, 'HKCU');" in runs
    restore = _pascal_block(s, "procedure RestoreTrayRuns;")
    assert "RegWriteStringValue(HKLM, TrayRunKey, TrayRunName, RemovedTrayRunHklm)" in restore
    before = _pascal_block(s, "procedure StopTraysBeforeRemoval;")
    assert before.index("StopTrays;") < before.index("if not TrayRunning then") < before.index("Sleep(500);")
    running = _pascal_block(s, "function TrayRunning: Boolean;")
    assert r"ExpandConstant('{sys}\tasklist.exe'), '/FI " in running and "\t" not in running
    un = s[s.index("procedure CurUninstallStepChanged"):]
    un = un[: un.index("\nend;\n")]
    post = un[un.index("if CurUninstallStep = usPostUninstall then"): un.index("if CurUninstallStep <> usUninstall then")]
    main = un[un.index("if CurUninstallStep <> usUninstall then"):]
    # Removed first, then the trays ended, then the helper.
    assert main.index("RemoveTrayRuns;\n  StopTrays;") < main.index("ExecAndLogOutput(HelperExe, Params,")
    # Ended again right before each path that lets Uninstall remove the files.
    assert "if Code = 0 then\n    begin\n      StopTraysBeforeRemoval;\n      Done := True;\n    end" in main
    four = main[main.index("if Code = 4 then"):main.index("if Code = 3 then")]
    assert four.index("UninstallNotice(") < four.index("StopTraysBeforeRemoval;") < four.index("Done := True;")
    # Stopped short, or anything raised from the helper run to the last
    # notice: the sign-in starts come back (never on success), Domovoi
    # stays installed. Exit only outside the try.
    guarded = main[main.index("  Done := False;\n  try\n"): main.index("  finally\n    if not Done then\n      RestoreTrayRuns;\n  end;")]
    assert "ExecAndLogOutput(HelperExe, Params," in guarded and "UninstallNotice('The uninstaller stopped'" in guarded
    assert "Exit;" not in guarded and "RestoreTrayRuns;" not in guarded
    assert main.index("RemoveTrayRuns;") < main.index("  Done := False;\n  try\n")
    assert main.rstrip().endswith("  finally\n    if not Done then\n      RestoreTrayRuns;\n  end;\n  if Done then\n    Exit;\n  Abort;")
    # The post-uninstall HKCU check is case-blind, like RemoveTrayRunValue's.
    assert "(Pos('domovoitray.exe', Lowercase(Later)) > 0)" in post and "Pos('DomovoiTray.exe'" not in s
    # The tray's file retried after Uninstall's own removal, before the folder.
    assert post.index(r"Later := ExpandConstant('{app}\DomovoiTray.exe');") < post.index("DeleteFile(Later)") \
        < post.index("RemoveDir(ExpandConstant('{app}'))")
    tray = (WIN / "tray" / "Program.cs").read_text(encoding="ascii")
    assert tray.index("Startup.SetupCopyOrphaned(exe, machine, opt.Autostart, Startup.SetupFolder)) return 0;") \
        < tray.index("LocalCopy.Ensure(exe, machine)")


def test_kept_data_newest_by_the_disk_and_carry_on_names_what_it_leaves():
    """2026-12-09 VM test: the identity page picked the kept folder whose
    NAME had the latest time, and a small disk showed as "0.0 GB"; carrying
    on with a waiting brought-back disk didn't name, in Setup's log, the
    other kept folders it leaves as they are. Ranking by the disk's last
    write within each rank and the size text are unit-tested (Tests.cs)."""
    kept = (WIN / "helper" / "KeptData.cs").read_text(encoding="ascii")
    assert "ranked.Add(new KeptFolder(d, rank, Written(d)));" in kept
    assert "File.GetLastWriteTimeUtc(Path.Combine(dir, DiskName))" in kept
    find = kept[kept.index("public static void Find(Output o)"):]
    find = find[: find.index("\n        }\n")]
    assert 'o.Kv("kept_size", KeptName.SizeText(disk.Length));' in find and "kept_gb" not in find
    assert find.index('o.Kv("carry_on"') < find.index('foreach (string other in all) o.Kv("kept_left", other);') \
        < find.index("if (waiting || all.Count == 0) return;")
    common = (WIN / "common" / "KeepIdentity.cs").read_text(encoding="ascii")
    order = common[common.index("public static List<string> Order("):]
    order = order[: order.index("\n        }\n")]
    assert "b.Written.CompareTo(a.Written)" in order and "StringComparer.Ordinal" not in order
    s = SCRIPT.read_text(encoding="ascii")
    assert "kept_gb" not in s and s.count("KvValue(Lines, 'kept_size') + ').") == 2
    left = _pascal_block(s, "procedure LogKeptLeft(")
    assert "KvValues(Lines, 'kept_left')" in left and "' as it is');" in left
    look = _pascal_block(s, "procedure FindKeptData")
    carry = look[look.index("if KeptCarryOn then\n  begin"): look.index("else if (KeptDir <> '')")]
    assert "LogKeptLeft(Lines);" in carry
    waiting = _pascal_block(s, "function KeptWaitingNow")
    assert "if Result then\n      LogKeptLeft(Lines);" in waiting


@requires_windows_build
def test_build_script_parses():
    cmd = (
        "$e = $null; $t = $null; "
        f"[void][System.Management.Automation.Language.Parser]::ParseFile('{BUILD}', [ref]$t, [ref]$e); "
        "if ($e.Count) { $e | ForEach-Object { $_.Message }; exit 1 }"
    )
    proc = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", cmd], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr


@requires_windows_build
def test_build_and_unit_tests():
    """Compiles DomovoiHost.exe and DomovoiSetupHelper.exe and runs the C#
    unit tests; also compiles DomovoiSetup.exe when Inno Setup 6 is here."""
    iscc = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
        Path(os.environ.get("ProgramFiles(x86)", "")) / "Inno Setup 6" / "ISCC.exe",
    ]
    args = [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(BUILD)]
    if not any(p.is_file() for p in iscc):
        args.append("-SkipInstaller")
    proc = subprocess.run(args, capture_output=True, text=True, timeout=900)
    assert proc.returncode == 0, proc.stdout[-6000:] + proc.stderr[-3000:]
    assert re.search(r"^\d+ passed, 0 failed$", proc.stdout, re.M), proc.stdout[-3000:]
    if any(p.is_file() for p in iscc):
        # Both Setups: the server's and the satellite's (2026-10-21).
        for name in ("DomovoiSetup.exe", "DomovoiSatelliteSetup.exe"):
            assert re.search(r"^built .*\\" + re.escape(name) + r" \(\d+ bytes, sha256 [0-9a-f]{64}\)$",
                             proc.stdout, re.M), name


def _pascal_block(s: str, header: str) -> str:
    block = s[s.index(header):]
    return block[: block.index("\nend;")]


def test_the_update_mode_asks_nothing_and_never_uninstalls():
    """The Windows update's silent repair (design note
    WINDOWS-ONE-UPDATE-2026-10-22): /update=1 runs only silently and only
    over an install, takes the household's saved answers, and a failure
    never answers "Remove what Setup has changed" (an uninstall, which
    deletes the database) nor parks the service; the result goes to
    /updateresult, and the tray starts again."""
    s = SCRIPT.read_text(encoding="ascii")
    init = _pascal_block(s, "function InitializeSetup")
    assert "UpdateMode := ExpandConstant('{param:update|0}') = '1';" in init
    assert "if not WizardSilent then" in init and "if not ReadSavedAnswers then" in init
    saved = _pascal_block(s, "function ReadSavedAnswers")
    assert "RunHelper(TmpHelper, 'saved-answers'" in saved
    # Every question that could stand in a silent run stops instead.
    retry = _pascal_block(s, "function RetryOrStop")
    assert retry.index("if UpdateMode then") < retry.index("TaskDialogMsgBox")
    ports = _pascal_block(s, "function ResolvePorts")
    assert ports.index("if UpdateMode then") < ports.index("TaskDialogMsgBox")
    pre = _pascal_block(s, "function RunPreflight")
    assert pre.index("if UpdateMode then") < pre.index("if SuppressibleMsgBox(")
    wait = _pascal_block(s, "function WaitForHost")
    assert wait.index("if UpdateMode then") < wait.index("if SuppressibleMsgBox(")
    # The undo question is never asked in update mode, and UndoOnExit is
    # only ever set by it.
    step = _pascal_block(s, "procedure CurStepChanged")
    assert step.index("if not InstallOk and UpdateMode then") < step.index("UndoOnExit := SuppressibleMsgBox(")
    assert "else if not InstallOk then" in step
    assert s.count("UndoOnExit := SuppressibleMsgBox(") == 1
    assert [line.strip() for line in s.splitlines() if "UndoOnExit :=" in line] == [
        "UndoOnExit := SuppressibleMsgBox(FailureText + #13#10#13#10 + 'Remove what Setup has changed so far? "
        "If you keep it, you can run Setup again later to carry on. Either way, the last page has a "
        "Copy logs button.',",
        "UndoOnExit := False;",
        "UndoOnExit := False;",
    ]
    deinit = _pascal_block(s, "procedure DeinitializeSetup")
    assert deinit.index("UndoOnExit := False;") < deinit.index("if UndoOnExit and FileExists(ExpandConstant('{uninstallexe}'))")
    assert "WriteUpdateResult;" in deinit and "if TraysStopped then\n      StartTray;" in deinit
    # The household's answers, kept.
    assert "Result := SavedInternet;" in _pascal_block(s, "function InternetAnswer")
    assert "Result := 'keep';" in _pascal_block(s, "function AiPrepareArg")
    assert "Root := SavedMediaRoot;" in s
    # The Linux part first, before the host is stopped or a file replaced.
    prep = _pascal_block(s, "function PrepareToInstall")
    assert prep.index("'linux-update --wait'") < prep.index("'host-stop'") < prep.index("StopTrays;")
    assert "GetCustomSetupExitCode" in s and "Result := 10;" in _pascal_block(s, "function GetCustomSetupExitCode")
    result = _pascal_block(s, "procedure WriteUpdateResult")
    assert "CompareText(ExtractFileName(Path), 'result.txt') <> 0" in result


def test_a_failed_setup_over_an_existing_domovoi_keeps_it():
    """A hand-run Setup over an existing Domovoi (a repair or an upgrade:
    the documented repair path, and what a household does when the tray's
    update breaks) isn't update mode. When it failed, it offered "Remove
    what Setup has changed so far? (Recommended ...)", whose Yes ran the
    uninstaller with /KEEPDATA=0 and deleted the database and the house
    identity; No parked DomovoiHost (stopped, Manual). Now: whether a
    Domovoi with data is here is decided before anything changes, and its
    failure never offers the undo, never parks, and starts DomovoiHost
    again; a first install's question has No as its default."""
    s = SCRIPT.read_text(encoding="ascii")
    # Decided once, in InitializeSetup, before anything changes (and so
    # again after a first install's restart, still before any disk).
    init = _pascal_block(s, "function InitializeSetup")
    assert "ExistingHouse := FindExistingHouse;" in init
    assert s.count("ExistingHouse := ") == 1
    find = _pascal_block(s, "function FindExistingHouse")
    assert "RunHelper(TmpHelper, 'existing-house'" in find
    assert "Result := KvValue(Lines, 'house') <> 'no';" in find
    assert r"FileExists(ExpandConstant('{commonappdata}\Domovoi\distro\ext4.vhdx'))" in find
    assert init.index("ExistingHouse := FindExistingHouse;") < init.index("Result := True;")
    # The helper's verb: read-only, from Setup's temporary folder.
    program = (WIN / "helper" / "Program.cs").read_text(encoding="ascii")
    assert '"existing-house", "help" }' in program
    assert 'case "existing-house": Steps.ExistingHouse(o); return 0;' in program
    steps = (WIN / "helper" / "Steps.cs").read_text(encoding="ascii")
    verb = steps[steps.index("public static void ExistingHouse"):]
    verb_all = verb[: verb.index("\n        }\n\n")]
    verb = verb[: verb.index("\n        }\n")]
    assert "File.Exists(Paths.DistroDisk)" in verb
    assert 'Json.Bool(st, "imported") == true' in verb and 'Json.Str(st, "result") == "ok"' in verb
    assert 'o.Kv("house", disk || imported || provisioned ? "yes" : "no");' in verb
    # The failure over an existing Domovoi: no question, no host-park.
    step = _pascal_block(s, "procedure CurStepChanged")
    existing = step[step.index("else if not InstallOk and ExistingHouse then"): step.index("else if not InstallOk then")]
    assert "UndoOnExit" not in existing and "host-park" not in existing and "MsgBox" not in existing
    assert step.index("if not InstallOk and UpdateMode then") < step.index("else if not InstallOk and ExistingHouse then") \
        < step.index("UndoOnExit := SuppressibleMsgBox(") < step.index("'host-park'")
    # The first install's question: No is the default (also when message
    # boxes are suppressed), and nothing calls it recommended.
    assert "mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES;" in step
    assert "(Recommended" not in step and "Recommended unless" not in s
    # Data brought back from the last install is never offered for removal.
    assert step.index("if UseKeptDir = '' then") < step.index("UndoOnExit := SuppressibleMsgBox(")
    # DomovoiHost put back as Setup found it, not before a restart.
    prep = _pascal_block(s, "function PrepareToInstall")
    assert prep.index("RunHelper(AppHelper, 'host-status'") < prep.index("HostStopped := True;") < prep.index("'host-stop'")
    assert prep.count("RestartPending := True;") == prep.count("NeedsRestart := True;") == 2
    deinit = _pascal_block(s, "procedure DeinitializeSetup")
    branch = deinit[deinit.index("else if ExistingHouse then"):]
    branch = branch[: branch.index("\n  end;")]
    assert "UndoOnExit := False;" in branch and "UndoOnExit := True" not in branch
    assert "if HostStopped and not InstallOk and not RestartPending and FileExists(AppHelper) then" in branch
    # Running: started again; stopped and Manual or Disabled (a parked
    # half-install that now counts as existing, or the owner's choice):
    # parked again, never left Automatic by the account step; stopped and
    # Automatic: stopped, start type kept.
    assert ("      if HostWasRunning then\n        HostVerb := 'host-start'\n"
            "      else if (HostStartType = 'manual') or (HostStartType = 'disabled') then\n        HostVerb := 'host-park'\n"
            "      else\n        HostVerb := 'host-stop';\n"
            "      if RunHelper(AppHelper, HostVerb, Lines, Code) and (Code = 0) then") in branch
    assert "StartTray;" in branch
    # The start type comes from the probe, before anything changes.
    assert "HostStartType := KvValue(Lines, 'start');" in find
    assert s.count("HostStartType := ") == 1
    assert 'o.Kv("start", start);' in verb_all and "s.StartType == ServiceStartMode.Manual" in verb_all
    assert deinit.index("else if ExistingHouse then") < deinit.index("if UndoOnExit and FileExists(ExpandConstant('{uninstallexe}'))")
    host_start = steps[steps.index("public static void HostStart"):]
    assert host_start.index("HostService.SetAutomatic(true);") < host_start.index("HostService.Start(")
    # host-park: the first install's No, and the existing house that was
    # parked (stopped, Manual) before Setup.
    assert s.count("'host-park'") == 2
    # The fallback counts a linked distro folder, as the helper does.
    assert "not IsPlainDir(ExpandConstant('{commonappdata}" in find
    # A Preparing-page failure over an existing Domovoi says it is kept,
    # and, before a restart, that Domovoi starts again after it.
    wrap = _pascal_block(s, "function PrepareToInstall(var NeedsRestart: Boolean): String;\nbegin")
    assert "Result := PrepareToInstallSteps(NeedsRestart);" in wrap
    assert "if (Result = '') or UpdateMode or not ExistingHouse then" in wrap
    assert "'Your Domovoi and its data are kept as they were.'" in wrap
    assert "if RestartPending and HostStopped and HostWasRunning then" in wrap and "starts again after the restart" in wrap
    # The finish page: what failed, Copy logs, and the house kept.
    finish = _pascal_block(s, "procedure ShowFinish")
    assert "CopyLogsButton.Visible := not InstallOk and FileExists(AppHelper);" in finish
    assert finish.index("if ExistingHouse then") < finish.index("else if UndoOnExit then")
    assert "FailureText + #13#10#13#10 + 'Your Domovoi and its data are kept as they were. Run Setup again to carry on.'" in finish
    stop = _pascal_block(s, "function StopConfirmed")
    assert "Your Domovoi and its data are kept as they were" in stop
    # The uninstaller: a silent /KEEPDATA=0 removes the data only for
    # Setup's own undo of a first install (/SETUPUNDO=1); the interactive
    # "Remove everything" is unchanged.
    assert "'/SILENT /NORESTART /KEEPDATA=0 /SETUPUNDO=1'" in deinit
    assert [line.strip() for line in s.splitlines() if "{uninstallexe}'), '" in line] == [
        "Exec(ExpandConstant('{uninstallexe}'), '/SILENT /NORESTART /KEEPDATA=0 /SETUPUNDO=1', '', SW_SHOWNORMAL, ewNoWait, Code);"
    ]
    uninit = _pascal_block(s, "function InitializeUninstall")
    silent = uninit[uninit.index("if UninstallSilent then"): uninit.index("Choice := TaskDialogMsgBox(")]
    assert "if not UninstallKeepData and (ExpandConstant('{param:setupundo|0}') <> '1') then" in silent
    assert "UninstallKeepData := True;" in silent
    assert "UninstallKeepData := Choice = IDYES;" in uninit


def test_a_silent_setup_runs_through_and_comes_back_silent():
    """The 2026-12-07 VM test: a /VERYSILENT /SUPPRESSMSGBOXES
    /internet=always first install stopped at the internet page ("Failed to
    proceed to next wizard page": its Next waited for a click), came back
    after the restart as the full wizard, and stood at the Linux system's
    Retry / Copy logs / Stop and at the uninstaller's notice."""
    s = SCRIPT.read_text(encoding="ascii")
    code = s.split("[Code]", 1)[1]
    # /internet= picks the radio (so Next is enabled), only a valid answer.
    param = _pascal_block(s, "function InternetParam")
    assert "(Result <> 'always') and (Result <> 'sometimes') and (Result <> 'never')" in param
    assert "Result := InternetParam;" in _pascal_block(s, "function InternetAnswer")
    page = _pascal_block(s, "procedure CurPageChanged")
    internet = page[page.index("else if CurPageID = InternetPage.ID then"):]
    internet = internet[: internet.index("WizardForm.NextButton.Enabled :=")]
    for radio, word in (("RadioAlways", "always"), ("RadioSometimes", "sometimes"), ("RadioNever", "never")):
        assert f"InternetParam = '{word}' then\n      {radio}.Checked := True" in internet
    # The resume after a restart runs the way this Setup was started.
    switches = _pascal_block(s, "function ResumeSwitches")
    for flag in ("/SILENT", "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/LOG"):
        assert f"'{flag}'" in switches
    assert "'-resume'" in switches and "AddQuotes(" in switches
    # A relative /LOG= is made full first (the run after the restart starts
    # elsewhere); the update comes back as the update it was.
    assert switches.index("LogPath := ExpandFileName(LogPath);") < switches.index("'-resume'")
    assert "Result := Result + ' /update=1';" in switches
    assert "' /updateresult=' + AddQuotes(ExpandConstant('{param:updateresult|}'))" in switches
    # ... but never runs the Linux part again: no /linuxfirst=1, and what
    # the first run's Linux part did comes along for the result's linux=.
    assert "/linuxfirst" not in switches.split("{ Never /linuxfirst=1")[0] and "' /linuxfirst=1'" not in switches
    assert "if IsLinuxOutcome(LinuxOutcome) then\n      Result := Result + ' /linuxoutcome=' + LinuxOutcome;" in switches
    init = _pascal_block(s, "function InitializeSetup")
    assert "if UpdateMode and IsLinuxOutcome(ExpandConstant('{param:linuxoutcome|}')) then\n    LinuxOutcome := ExpandConstant('{param:linuxoutcome|}');" in init
    assert "Text := Text + 'linux=' + LinuxOutcome" in _pascal_block(s, "procedure WriteUpdateResult")
    line = _pascal_block(s, "function ResumeLine")
    assert "Result := AddQuotes(ResumeExe) + ResumeSwitches(LogMode) + ' /resume=1';" in line
    assert line.index("if not UpdateMode then") < line.index("' /internet=' + InternetAnswer")
    entry = _pascal_block(s, "function CreateRunOnceEntry")
    assert ("Data := ResumeLine(ResumeExe, 0);\n  if (Length(Data) > ResumeLineMax) and PrepareResumeLogDir then\n    Data := ResumeLine(ResumeExe, 1);\n"
            "  if Length(Data) > ResumeLineMax then\n    Data := ResumeLine(ResumeExe, 2);") in entry
    # Still too long: stop before the restart, in plain words, at once.
    assert entry.index("if Length(Data) > 260 then") < entry.index("ResumeTooLong := True;") < entry.index("RegWriteStringValue(")
    assert "and Windows runs only 260" in entry
    assert "Stop := UpdateMode or WizardSilent or ResumeTooLong;" in _pascal_block(s, "function ArrangeResume")
    assert "Log('Resume: the entry is ' + IntToStr(Length(Data))" in entry
    # On a resume, only a valid /internet= skips the page.
    assert "if Resumed and (InternetParam <> '') then" in _pascal_block(s, "function ShouldSkipPage")
    # Shown, the page's radio wins over /internet=.
    assert "if (Result <> '') and not InternetPageShown then" in _pascal_block(s, "function InternetAnswer")
    # Every question an install can stop at takes its safe answer when
    # message boxes are suppressed: Stop, Cancel, No.
    retry = _pascal_block(s, "function RetryOrStop")
    assert "SuppressibleTaskDialogMsgBox(Instruction, Text + #13#10#13#10 + LogsHint, mbError, MB_ABORTRETRYIGNORE, ['Retry', 'Copy logs', 'Stop Setup'], 0, IDABORT)" in retry
    assert "MB_RETRYCANCEL, ['Retry', CancelLabel], 0, IDCANCEL)" in _pascal_block(s, "function ResolvePorts")
    pre = _pascal_block(s, "function RunPreflight")
    assert "mbError, MB_RETRYCANCEL, IDCANCEL) = IDRETRY then" in pre
    assert pre.count("0, IDABORT);") == 2 and "['Check again', 'Cancel Setup'], 0, IDCANCEL)" in pre
    assert "mbConfirmation, MB_YESNO, IDNO) <> IDYES then" in _pascal_block(s, "function WaitForHost")
    install = code[: code.index("function InitializeUninstall")]
    for line in install.splitlines():
        t = line.strip()
        if "MsgBox(" in t and "Suppressible" not in t:
            # Only what the household clicked for (Copy logs, Stop Setup),
            # and the resume copy's question, which a silent run never asks
            # (ArrangeResume: Stop := UpdateMode or WizardSilent).
            assert ("logs" in t) or t.startswith("Stop := MsgBox('Stop Setup now?") or t.startswith("Stop := TaskDialogMsgBox('Setup couldn''t copy itself"), t
    # The uninstaller's notices: always logged; hidden only under
    # /VERYSILENT or /SUPPRESSMSGBOXES (the Suppressible box), never when
    # it stopped, isn't finished or left Domovoi's firewall rules open.
    notice = _pascal_block(s, "procedure UninstallNotice")
    assert notice.index("Log('Uninstall notice: '") < notice.index("if Always then") < notice.index("if UninstallVerySilent then") \
        < notice.rindex("SuppressibleTaskDialogMsgBox(")
    # Always: shown under /SILENT and /VERYSILENT, but /SUPPRESSMSGBOXES
    # (an unattended uninstall) never blocks on it (owner, 2026-12-07).
    always = notice[notice.index("if Always then"): notice.index("if UninstallVerySilent then")]
    assert "SuppressibleTaskDialogMsgBox(Instruction, Text, Typ, MB_YESNO, ['OK', 'Copy logs'], 0, IDYES)" in always
    assert "UninstallVerySilent" not in always
    assert "if UninstallSilent then" not in notice
    step = _pascal_block(s, "procedure CurUninstallStepChanged")
    assert "mbInformation, HelperExe, LogFile,\n          KvValue(UninstLines, 'left_byhand') = '1');" in step
    assert step.count("HelperExe, LogFile, True);") == 2 and step.count("HelperExe, LogFile, False);") == 2
    uninstall = (WIN / "helper" / "Uninstall.cs").read_text(encoding="ascii")
    assert 'if (UninstallRunner.IsByHand(l.Step.Kind)) { o.Kv("left_byhand", "1"); break; }' in uninstall


def test_the_resume_entry_fits_what_windows_runs():
    """A RunOnce value is "a command line no longer than 260 characters"
    (MS Learn, "Run and RunOnce Registry Keys"). The tray's update, which
    carries the most switches, rebuilt here the way ResumeSwitches and
    ResumeLine build it, fits once the log is left out; a plain install
    with a long /LOG= fits once its log is the short fixed one."""
    s = SCRIPT.read_text(encoding="ascii")
    m = re.search(r"^\s*ResumeLineMax = (\d+);", s, re.M)
    assert m and int(m.group(1)) <= 260
    limit = int(m.group(1))
    exe = '"C:\\Program Files\\Domovoi\\resume\\DomovoiSetup-5.exe"'
    run = "C:\\ProgramData\\Domovoi\\updates\\20261207-235959-0123abcd"
    update_switches = " /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /NOCANCEL /SP-"
    update = exe + update_switches + " /update=1" + ' /updateresult="' + run + '\\result.txt"' + " /linuxoutcome=nothing_new" + " /resume=1"
    assert len(update) <= limit, len(update)
    short_log = ' /LOG="C:\\Program Files\\Domovoi\\setup-logs\\resume.log"'
    install = (exe + " /VERYSILENT /SUPPRESSMSGBOXES /NORESTART" + short_log + " /resume=1 /internet=sometimes /ai=yes"
               + ' /mediaroot="C:\\Users\\Public\\Domovoi"' + " /nodenylogon=1")
    assert len(install) <= limit, len(install)
    # The short log is under {app} (C:\Program Files\Domovoi: only
    # administrators can make or change anything there), never in a
    # folder ordinary users can make first (review 2026-12-08), and it
    # goes with the program.
    assert "Result := ExpandConstant('{app}\\setup-logs\\resume.log');" in _pascal_block(s, "function ResumeLogPath")
    assert "MakeResumeDir(ExtractFileDir(ResumeLogPath), Code)" in _pascal_block(s, "function PrepareResumeLogDir")
    code = s.split("[Code]", 1)[1]
    assert "Domovoi-setup" not in s and "{commonappdata}\\Domovoi-setup" not in code
    assert "icacls" not in _pascal_block(s, "function PrepareResumeLogDir")
    assert 'Type: filesandordirs; Name: "{app}\\setup-logs"' in s.split("[UninstallDelete]")[1].split("[Messages]")[0]
    assert len(short_log) - len(' /LOG=""') == len("C:\\Program Files\\Domovoi\\setup-logs\\resume.log")


def test_kept_data_brought_back_is_never_deleted():
    """The 2026-12-07 VM test: a keep-data uninstall kept the disk, a
    silent install brought it back (adopt-kept), its import failed, and the
    next uninstall deleted the disk as "never recorded as imported". Now
    adopt-kept records the adoption in the install record before the disk
    moves, the uninstall keeps any disk unless it is a first install's own
    never-imported disk in Setup's own undo (UninstallDisk, unit-tested in
    windows/tests/Tests.cs), and the undo of an adopting install keeps the
    data."""
    s = SCRIPT.read_text(encoding="ascii")
    kept = (WIN / "helper" / "KeptData.cs").read_text(encoding="ascii")
    adopt = kept[kept.index("public static void Adopt("):]
    assert adopt.index("l.AdoptedKept = true;") < adopt.index("Steps.SaveLedger(l);") < adopt.index("MoveDisk(kept, distro, full);")
    uninstall = (WIN / "helper" / "Uninstall.cs").read_text(encoding="ascii")
    assert "public static int Run(Output o, bool dry, bool keep, bool setupUndo)" in uninstall
    assert "keep = UninstallDisk.KeepData(keep, adopted, setupUndo);" in uninstall
    # No install record, or an unreadable one: counts as brought back.
    assert "bool adopted = UninstallDisk.Adopted(ledger);" in uninstall
    adopted = (WIN / "common" / "UninstallPlan.cs").read_text(encoding="ascii")
    assert "return record == null || record.AdoptedKept;" in adopted
    disk = uninstall[uninstall.index("static string KeepOrDropDisk("):]
    disk = disk[: disk.index("\n        }\n")]
    assert "UninstallDisk.Decide(true, imported, UninstallKeptDisk.Adopted, UninstallKeptDisk.SetupUndo, keep)" in disk
    assert 'Json.Bool(st, "imported") != true' not in disk
    program = (WIN / "helper" / "Program.cs").read_text(encoding="ascii")
    assert 'Uninstall.Run(o, dry, a.Flag("--keep-data"), a.Flag("--setup-undo"))' in program
    plan = (WIN / "common" / "UninstallPlan.cs").read_text(encoding="ascii")
    decide = plan[plan.index("public static DiskFate Decide("):]
    decide = decide[: decide.index("\n        }\n")]
    assert "if (imported || adopted || keepAsked) return DiskFate.Keep;" in decide and "return setupUndo ? DiskFate.Drop : DiskFate.Keep;" in decide
    # The uninstaller passes --setup-undo only for Setup's own undo.
    step = _pascal_block(s, "procedure CurUninstallStepChanged")
    assert "if ExpandConstant('{param:setupundo|0}') = '1' then\n        Params := Params + ' --setup-undo';" in step


def test_a_brought_back_disk_is_never_replaced_or_deleted():
    """Security review 2026-12-08: a brought-back disk whose import failed;
    Setup run again wrote the job without --import-in-place (its kept
    folder was gone), DomovoiHost set the disk aside as a half-finished
    import and imported a fresh, empty house, and any uninstall then
    deleted the set-aside disk with C:\\ProgramData\\Domovoi. The decisions
    (KeptImport, UninstallDisk) are unit-tested in windows/tests/Tests.cs;
    this checks they are the ones used."""
    steps = (WIN / "helper" / "Steps.cs").read_text(encoding="ascii")
    job = steps[steps.index("public static void WriteJob("):]
    assert "bool inPlace = KeptImport.InPlace(importInPlace, l.AdoptedKept, File.Exists(Paths.DistroDisk), hostImported);" in job
    assert job.index("importInPlace = inPlace;") < job.index("job.ImportInPlace = importInPlace;")
    assert "job.KeptDisk = l.AdoptedKept;" in job and "old.KeptDisk == job.KeptDisk" in job
    host = (WIN / "host" / "Host.cs").read_text(encoding="ascii")
    imp = host[host.index("        bool Import(HostJob job)"):]
    imp = imp[: imp.index("\n        }\n")]
    assert "LeftDisk what = KeptImport.WithDisk(exists, before, job.ImportInPlace, kept);" in imp
    assert "bool kept = job.KeptDisk || (exists && !before && !job.ImportInPlace && Ledger.RecordSaysAdoptedKept());" in imp
    # The disk is set aside only on SetAside, and Refuse comes before it.
    assert imp.index("if (what == LeftDisk.Refuse)") < imp.index("if (what == LeftDisk.SetAside)") < imp.index("File.Move(vhd, aside)")
    assert "UninstallDisk.SetAsidePrefix" in imp and '".unregistered-"' not in host
    uninstall = (WIN / "helper" / "Uninstall.cs").read_text(encoding="ascii")
    assert ("return KeepSetAsideDisks(notes, o) ?? KeepOrDropDisk(notes, o, keep) ?? DeleteProgramData(" in uninstall)
    assert "UninstallDisk.Decide(true, imported, UninstallKeptDisk.Adopted, UninstallKeptDisk.SetupUndo, keep)" in uninstall
    aside = uninstall[uninstall.index("static string KeepSetAsideDisks("):]
    aside = aside[: aside.index("\n        }\n")]
    assert "UninstallDisk.IsSetAside(Path.GetFileName(f))" in aside and "MoveToKept(f," in aside
    # Setup counts a set-aside disk as a house too, and offers known houses first.
    assert "UninstallDisk.IsSetAside(Path.GetFileName(f))) disk = true;" in steps
    kept = (WIN / "helper" / "KeptData.cs").read_text(encoding="ascii")
    assert "return KeptName.Order(ranked);" in kept and "KeptName.Rank(ReadNote(d))" in kept
    # The refusals say the way out, so "run Setup again" can't loop.
    assert host.count("+ KeptWayOut, null);") == 2
    assert "uninstall Domovoi choosing Keep my data" in host and "don't bring the kept data back" in host
    assert "If it keeps" in DOC.read_text(encoding="utf-8")


def test_every_helper_switch_setup_passes_parses():
    """The 2026-12-08 VM test: Setup's own undo passed `uninstall
    --setup-undo`, but the helper's parser didn't list --setup-undo among
    the switches without a value, so it stopped with "--setup-undo needs a
    value" and the undo never ran. Every --switch the helper reads that
    DomovoiSetup.iss passes it is either in Args.ValueLess or followed by
    a value: more text in the same string, or a `' + ...` that isn't
    another ' --switch'."""
    s = SCRIPT.read_text(encoding="ascii")
    code = s.split("[Code]", 1)[1]
    program = (WIN / "helper" / "Program.cs").read_text(encoding="ascii")
    block = program[program.index("public static readonly string[] ValueLess"):]
    block = block[: block.index("};")]
    value_less = set(re.findall(r'"(--[a-z0-9-]+)"', block))
    assert "--setup-undo" in value_less and "--keep-data" in value_less
    helper = "".join(p.read_text(encoding="ascii") for p in (WIN / "helper").glob("*.cs"))
    known = set(re.findall(r'a\.(?:Flag|Opt|Req)\("(--[a-z0-9-]+)"\)', helper))
    # Every value-less switch the helper reads with Flag, and every Flag is listed.
    flags = set(re.findall(r'a\.Flag\("(--[a-z0-9-]+)"\)', helper))
    assert flags <= value_less, flags - value_less
    values = set(re.findall(r'a\.(?:Opt|Req)\("(--[a-z0-9-]+)"\)', helper))
    assert not (values & value_less), values & value_less
    # The code without its comments ({ ... } and // outside strings).
    out, i, in_str = [], 0, False
    while i < len(code):
        c = code[i]
        if in_str:
            out.append(c)
            if c == "'":
                in_str = False
            elif c == "\n":
                in_str = False
            i += 1
        elif c == "'":
            in_str = True
            out.append(c)
            i += 1
        elif c == "{" and not code.startswith("{#", i):
            i = code.index("}", i) + 1
        elif code.startswith("//", i):
            i = code.index("\n", i)
        else:
            out.append(c)
            i += 1
    code = "".join(out)
    checked = set()
    for m in re.finditer(r"--([a-z0-9][a-z0-9-]*)", code):
        name = "--" + m.group(1)
        if name not in known:
            continue
        line_start = code.rfind("\n", 0, m.start()) + 1
        if code[line_start: m.start()].count("'") % 2 == 0:
            continue  # not inside a string
        checked.add(name)
        rest = code[m.end():]
        if name in value_less:
            continue
        where = code[max(0, m.start() - 60): m.end() + 40].replace("\n", " ")
        if rest.startswith(" ") and not rest.startswith(" '") and not rest.startswith(" -"):
            continue  # a value in the same string: '--kind ' + ... has a space then a quote
        after = rest.lstrip(" ")
        assert after.startswith("'"), f"{name} has no value: {where}"
        after = after[1:].lstrip(" ")
        assert after.startswith("+"), f"{name} ends a string with nothing after it: {where}"
        nxt = after[1:].lstrip(" ")
        assert not nxt.startswith("' --"), f"{name} is followed by another switch, not a value: {where}"
    # The undo's switch, and the others the helper reads, were all seen.
    assert {"--setup-undo", "--keep-data", "--offline", "--kind", "--dest", "--internet"} <= checked


def test_setup_installs_only_in_program_files():
    """Inno's /DIR= still works with the folder page off (review
    2026-12-08): a folder at a drive's root that a standard user made and
    owns would hold DomovoiHost.exe, the elevated helper and the resume
    copy. Setup refuses any folder but {autopf}\\Domovoi, before it changes
    anything, and an install recorded elsewhere too."""
    s = SCRIPT.read_text(encoding="ascii")
    setup = s.split("[Code]")[0]
    assert "DefaultDirName={autopf}\\Domovoi" in setup and "DisableDirPage=yes" in setup and "UsePreviousAppDir=no" in setup
    check = _pascal_block(s, "function AppDirProblem")
    assert "Want := ExpandConstant('{autopf}\\Domovoi');" in check
    assert "if CompareText(Got, RemoveBackslash(Want)) <> 0 then" in check and "Got := RemoveBackslash(WizardDirValue);" in check
    assert "/DIR= isn''t supported" in check and "Nothing was changed." in check
    assert "'Inno Setup: App Path', Prev)" in check and "CompareText(RemoveBackslash(Prev), RemoveBackslash(Want)) <> 0" in check
    # Before the preflight on the first page, and first in PrepareToInstall.
    nxt = _pascal_block(s, "function NextButtonClick")
    welcome = nxt[nxt.index("if CurPageID = wpWelcome then"):]
    assert welcome.index("Problem := AppDirProblem;") < welcome.index("Result := RunPreflight;")
    assert "if not WizardSilent then\n        SuppressibleMsgBox(Problem, mbCriticalError, MB_OK, IDOK);" in welcome
    prep = _pascal_block(s, "function PrepareToInstall(var NeedsRestart: Boolean): String;\nbegin")
    assert prep.index("Result := AppDirProblem;") < prep.index("PrepareToInstallSteps(NeedsRestart)")


def test_a_failed_finish_page_shows_all_its_text():
    """The finish page after a failure (2026-12-07 VM test): the setup
    code's hidden controls still took their room, so the logs' note ran
    off the page under Copy logs. A failure lays out the note, then the
    button, kept inside the page."""
    s = SCRIPT.read_text(encoding="ascii")
    lay = _pascal_block(s, "procedure LayoutFinishControls")
    fail = lay[lay.index("if not CodeTitle.Visible and not OpenButton.Visible then"): lay.index("  { Tight:")]
    assert fail.index("LanText.SetBounds(") < fail.index("LanText.AdjustHeight;") < fail.index("CopyLogsButton.SetBounds(")
    assert "if Y + ScaleY(25) > WizardForm.FinishedPage.ClientHeight then" in fail
    assert "Exit;" in fail
    show = _pascal_block(s, "procedure ShowFinish")
    assert show.index("CodeTitle.Visible := HasCode;") < show.index("OpenButton.Visible := InstallOk;") < show.index("LayoutFinishControls;")


def test_the_update_mode_after_review_round_1():
    """Review round 1 of the Windows update: a failed silent repair starts
    DomovoiHost again (it was stopped to replace its file: the media folder
    on an unplugged drive used to leave Domovoi down), one Setup at a time
    (SetupMutex), the 418 MB Ubuntu image not downloaded again when
    DomovoiHost's folder holds the pinned one, and the result written only
    into the administrators' run folder."""
    s = SCRIPT.read_text(encoding="ascii")
    assert r"SetupMutex=Global\DomovoiSetup" in s.split("[Code]")[0]
    prep = _pascal_block(s, "function PrepareToInstall")
    assert prep.index("HostStopped := True;") < prep.index("'host-stop'")
    deinit = _pascal_block(s, "procedure DeinitializeSetup")
    assert "if HostStopped and not InstallOk and FileExists(AppHelper) then" in deinit
    assert deinit.index("RunHelper(AppHelper, 'host-start'") < deinit.index("WriteUpdateResult;")
    # The downloads (RunDownloads, online only since the offline kit).
    nxt = _pascal_block(s, "function RunDownloads")
    assert r"if UpdateMode and FileExists(ExpandConstant('{commonappdata}\Domovoi\host\in\{#UbuntuName}')) then" in nxt
    assert nxt.index("ImagePath := ExpandConstant('{commonappdata}") < nxt.index("AddDownload('{#UbuntuUrl}'")
    assert "'job' + OfflineArg + KitArg + IdentityJobArgs + ' --image ' + AddQuotes(ImagePath)" in s
    result = _pascal_block(s, "procedure WriteUpdateResult")
    assert r"ExpandConstant('{commonappdata}\Domovoi\updates')" in result and "Pos('..', Path) > 0" in result


def test_the_resume_copy_reports_windows_error_and_never_dead_ends():
    """A household's Setup stopped with a bare "Runtime error (at 141:610):
    Setup could not copy itself to ... resume folder ... DomovoiSetup.exe" (2026-11):
    the copy before a restart raised, with no Windows error code. Now Setup
    calls Windows itself so the error has its code (log and message), says
    what to do in plain words with the log's path, offers Try again, and
    otherwise stops with that message instead of a Runtime error."""
    s = SCRIPT.read_text(encoding="ascii")
    setup = s.split("[Code]")[0]
    assert "SetupLogging=yes" in setup and r"SetupMutex=Global\DomovoiSetup" in setup
    code = s.split("[Code]", 1)[1]
    assert "RaiseException('Setup could not copy itself" not in code
    assert "CopyFile(ExpandConstant('{srcexe}')" not in code
    # Windows' own calls, so DLLGetLastError is the real error.
    assert "external 'CopyFileW@kernel32.dll stdcall'" in code
    assert "external 'CreateDirectoryW@kernel32.dll stdcall'" in code
    copy = _pascal_block(s, "function MakeResumeCopy(")
    assert "if CopyFileW(Src, ResumeExe, 0) <> 0 then" in copy
    assert copy.index("if CopyFileW(Src, ResumeExe, 0) <> 0 then") < copy.index("Code := DLLGetLastError;")
    assert "Log('Resume copy: copying to ' + ResumeExe + ' failed (try '" in copy
    assert "WinError(Code)" in copy
    mkdir = _pascal_block(s, "function MakeResumeDir(")
    assert "CreateDirectoryW(Dir, 0) = 0" in mkdir and "Code := DLLGetLastError;" in mkdir
    assert "IsPlainDir(Dir)" in mkdir
    assert "SysErrorMessage(Code)" in _pascal_block(s, "function WinError(")
    # The copy already there and identical (size and SHA-256) is used as it is.
    same = _pascal_block(s, "function SameCopy(")
    assert "FileSize64(Path, A) and FileSize64(Src, B) and (A = B)" in same
    assert "SameText(GetSHA256OfFile(Path), SrcSha)" in same
    assert copy.index("SrcSha := GetSHA256OfFile(Src);") < copy.index("if Existed and SameCopy(ResumeExe, Src, SrcSha) then")
    assert copy.index("if Existed and SameCopy(ResumeExe, Src, SrcSha) then") < copy.index("if CopyFileW(")
    assert "is already this Setup; using it" in copy
    # A locked earlier copy: retried, then another name in the same folder only.
    assert "Sleep(1000);" in copy and "IsLockError(Code)" in copy
    assert r"ResumeExe := Dir + '\DomovoiSetup-' + IntToStr(I) + '.exe';" in copy
    assert r"Dir := ExpandConstant('{app}\resume');" in copy
    assert "ResumeExe := Src;" in copy and "if SameText(ExtractFileDir(Src), Dir) then" in copy
    # The folder's rules: SYSTEM and Administrators full, Users read only.
    acl = _pascal_block(s, "procedure LockDownResumeDir(")
    assert "/inheritance:r /grant:r *S-1-5-18:(OI)(CI)F *S-1-5-32-544:(OI)(CI)F *S-1-5-32-545:(OI)(CI)RX" in acl
    assert copy.index("LockDownResumeDir(Dir);") < copy.index("if CopyFileW(")
    # Plain words: what happened, what to do, where the log is.
    advice = _pascal_block(s, "function ResumeAdvice(")
    assert "Your antivirus may have blocked it" in advice and "quarantine" in advice
    assert "Close any other Domovoi Setup window" in advice
    arrange = _pascal_block(s, "function ArrangeResume(")
    assert "'Setup couldn''t copy itself to carry on after the restart'" in arrange
    assert "['Try again', 'Stop Setup']" in arrange
    assert "'Setup''s log: ' + ExpandConstant('{log}')" in arrange
    assert "Stop := UpdateMode or WizardSilent or ResumeTooLong;\n    if not Stop then\n      Stop := TaskDialogMsgBox(" in arrange
    assert "and run Setup again." in arrange
    # PrepareToInstall stops with that message (no restart, no entry) when it fails.
    prep = _pascal_block(s, "function PrepareToInstall")
    for what in ("turning on Virtual Machine Platform", "installing WSL"):
        i = prep.index(f"Result := ArrangeResume('{what}');")
        assert prep.index("FailureText := Result;", i) < prep.index("NeedsRestart := True;", i)
    assert "CreateRunOnceEntry;" not in prep


# --- the memory page (1.6.0, windows/common/MemoryShare.cs) ---------------

MEMORY_SHARE = WIN / "common" / "MemoryShare.cs"


def _cs_const(name: str) -> str:
    m = re.search(rf'public const string {name} = "((?:[^"\\]|\\.)*)";', MEMORY_SHARE.read_text(encoding="ascii"))
    assert m, name
    return m.group(1).replace('\\"', '"')


def _iss_text() -> str:
    """The script's Pascal strings as they read (doubled quotes undone)."""
    return SCRIPT.read_text(encoding="ascii").replace("''", "'")


@pytest.mark.parametrize("name", ["WhatItIs", "Cost", "LowWarning", "TrainingNote", "TaskManager", "Scope"])
def test_the_memory_page_says_what_the_tray_says(name):
    """Setup's page and the tray's dialog say the same thing: Inno Setup
    can't call MemoryShare.cs, so its words are copied, and held equal here."""
    assert _cs_const(name) in _iss_text(), f"DomovoiSetup.iss lacks MemoryShare.{name}"


def test_the_memory_warning_is_the_dashboards():
    """Under 16 GB the page warns in the dashboard's own words (health.jsx,
    which writes a curly apostrophe) and at the core's threshold."""
    jsx = (REPO_ROOT / "web" / "static" / "health.jsx").read_text(encoding="utf-8")
    assert "the rooms\u2019 music may not all fit, and Domovoi gets slow." in jsx
    assert _cs_const("LowWarning").endswith("the rooms' music may not all fit, and Domovoi gets slow.")
    from domovoi import host_limits

    cs = MEMORY_SHARE.read_text(encoding="ascii")
    assert f"public const int WarnBelowGb = {host_limits.WARN_BELOW_GB};" in cs
    assert f"public const int TrainingGb = {host_limits.TRAINING_GB};" in cs
    s = SCRIPT.read_text(encoding="ascii")
    assert f"MemWarnBelowGb = {host_limits.WARN_BELOW_GB};" in s and f"MemTrainingGb = {host_limits.TRAINING_GB};" in s
    m = re.search(r"public const int StandardMinCapGb = (\d+);", (WIN / "common" / "Provision.cs").read_text(encoding="ascii"))
    assert m and f"MemStandardModelsGb = {m.group(1)};" in s


def test_the_memory_page_shape():
    """A slider (Windows' own trackbar: Inno Setup has none) over the
    preflight's range, starting at the automatic share or the household's
    choice; only a moved slider reaches the job, and the resume after a
    restart carries it; update mode and the resume skip the page."""
    s = SCRIPT.read_text(encoding="ascii")
    assert "CreateWindowExW(0, 'msctls_trackbar32'" in s
    for key in ("wsl_memory_min_gb", "wsl_memory_max_gb", "wsl_memory_chosen_gb", "ram_gb"):
        assert f"KvValue(Preflight, '{key}')" in s, key
    choice = _pascal_block(s, "function MemoryChoiceGb: Integer;")
    assert "{param:memgb|0}" in choice and "MemPicked <> MemStart" in choice
    assert "--lan-ip auto' + MemoryJobArg" in s
    assert "' /memgb=' + IntToStr(MemoryChoiceGb)" in s
    assert "Result := (PageID = MemPage.ID) or (PageID = AiPage.ID)" in s
    assert "CreateMemoryPage(PreflightPage.ID);" in s
    assert "StopMemoryTimer;" in _pascal_block(s, "procedure DeinitializeSetup;")
    # The helper's side: the range and the household's choice, and the job's pick.
    pre = (WIN / "helper" / "Preflight.cs").read_text(encoding="ascii")
    for key in ("wsl_memory_min_gb", "wsl_memory_max_gb", "wsl_memory_chosen_gb"):
        assert f'o.Kv("{key}"' in pre, key
    assert 'a.Opt("--memory-gb")' in (WIN / "helper" / "Program.cs").read_text(encoding="ascii")


def test_nothing_on_windows_runs_wsl_shutdown_but_the_host():
    """wsl --shutdown ends the CALLER's WSL session: from the tray or the
    helper (the household's account, or their administrator) it would stop
    every WSL distro of theirs. Only DomovoiHost, as domovoi-svc, runs it."""
    for path in [*(WIN / "tray").glob("*.cs"), *(WIN / "helper").glob("*.cs"), *(WIN / "common").glob("*.cs")]:
        text = path.read_text(encoding="ascii")
        assert '"--shutdown"' not in text, path.name
    assert '"--shutdown"' in (WIN / "host" / "Host.cs").read_text(encoding="ascii")


def test_setup_carries_on_from_a_waiting_brought_back_disk():
    """Security review 2026-12-08 (the f13eef620 read), notes 1, 3 and 4.
    A disk the 1.5.0 Setup brought back has no adopted_kept: the job step
    knows it by the last job (import_in_place, the disk there, never
    imported), records it and carries on. While such a disk waits, the
    identity page offers no other kept folder over it, and adopt-kept
    carries on instead of stopping at "already there", so a silent Setup
    does too. adopted_kept goes once DomovoiHost has recorded the import.
    The decisions (KeptImport.Waiting, ClearAdopted) are unit-tested in
    windows/tests/Tests.cs; this checks they are the ones used."""
    steps = (WIN / "helper" / "Steps.cs").read_text(encoding="ascii")
    job = steps[steps.index("public static void WriteJob("):]
    job = job[: job.index("\n        }\n")]
    assert "bool previousInPlace = PreviousJobInPlace();" in job
    assert "bool waiting = KeptImport.Waiting(l.AdoptedKept, previousInPlace, File.Exists(Paths.DistroDisk), hostImported);" in job
    # Recorded as brought back before the job is written (KeptDisk follows it).
    assert job.index("if (waiting && !l.AdoptedKept)") < job.index("l.AdoptedKept = true;") < job.index("job.KeptDisk = l.AdoptedKept;")
    assert job.index("if (ClearAdoptedIfImported(l, o)) SaveLedger(l);") < job.index("bool waiting = ")
    # The previous job is read before this one is written.
    assert job.index("PreviousJobInPlace()") < job.index("Json.WriteFile(Paths.Job, job.ToJson());")
    prev = steps[steps.index("public static bool PreviousJobInPlace()"):]
    prev = prev[: prev.index("\n        }\n")]
    assert "Json.ReadFile(Paths.Job)" in prev and "HostJob.FromJson(d).ImportInPlace" in prev
    clear = steps[steps.index("public static bool ClearAdoptedIfImported("):]
    clear = clear[: clear.index("\n        }\n")]
    assert "KeptImport.ClearAdopted(l.AdoptedKept, HostImported())" in clear and "l.AdoptedAt = null;" in clear
    imported = steps[steps.index("public static bool HostImported()"):]
    imported = imported[: imported.index("\n        }\n")]
    assert 'Json.Bool(hs, "imported") == true' in imported
    record_ai = steps[steps.index("public static void RecordAi("):]
    record_ai = record_ai[: record_ai.index("\n        }\n")]
    assert "bool changed = ClearAdoptedIfImported(l, o);" in record_ai and "if (changed) SaveLedger(l);" in record_ai
    # Setup runs record-ai every time Domovoi is ready, not only with an AI report.
    s = SCRIPT.read_text(encoding="ascii")
    wait = _pascal_block(s, "function WaitForHost")
    ready = wait[wait.index("if State = 'ready' then"):]
    ready = ready[: ready.index("Result := True;")]
    assert "if not RunHelper(AppHelper, 'record-ai', Ignored, Code) or (Code <> 0) then" in ready
    assert "if AiReported <> '' then" not in ready
    kept = (WIN / "helper" / "KeptData.cs").read_text(encoding="ascii")
    adopt = kept[kept.index("public static void Adopt("):]
    # Carrying on comes first, before the "already there" refusal and before
    # anything is recorded or moved.
    assert adopt.index("if (File.Exists(Paths.DistroDisk) && Steps.KeptWaiting(RecordOrNull()))") \
        < adopt.index("is already there; Setup won't replace a disk") < adopt.index("l.AdoptedKept = true;")
    assert adopt.index("if (Steps.HostImported())") < adopt.index("l.AdoptedKept = true;")
    assert 'o.Kv("carry_on", "yes");' in adopt
    assert "l.AdoptedAt = DateTime.UtcNow.ToString(UninstallDisk.TimeFormat, CultureInfo.InvariantCulture);" in adopt
    find = kept[kept.index("public static void Find(Output o)"):]
    find = find[: find.index("\n        }\n")]
    assert "bool waiting = Steps.KeptWaiting(RecordOrNull());" in find
    assert find.index('o.Kv("carry_on"') < find.index("if (waiting || all.Count == 0) return;") < find.index('o.Kv("kept_dir", d);')
    # Setup: no kept folder offered over a waiting disk; the other choices off.
    look = _pascal_block(s, "procedure FindKeptData")
    assert "KeptCarryOn := KvValue(Lines, 'carry_on') = 'yes';" in look
    assert "if not KeptCarryOn then\n      KeptDir := KvValue(Lines, 'kept_dir');" in look
    carry = look[look.index("if KeptCarryOn then\n  begin"): look.index("else if (KeptDir <> '')")]
    assert "RadioIdentityBackup.Enabled := False;" in carry and "RadioIdentityFresh.Enabled := False;" in carry
    # With KeptDir empty there is no adopt-kept and no --import-in-place from
    # Setup: the job step decides (KeptImport.InPlace).
    assert "if (not UpdateMode) and (KeptDir <> '') and RadioIdentityKept.Checked then" in _pascal_block(s, "function UseKeptDir")
    host = (WIN / "host" / "Host.cs").read_text(encoding="ascii")
    kept_import = host[host.index("        bool ImportKept()"):]
    kept_import = kept_import[: kept_import.index("\n        }\n")]
    # DomovoiHost records "imported" only after the import finished and WSL lists it.
    assert kept_import.index("if (r.ExitCode != 0 || reg != true)") < kept_import.index('UpdateState("imported", true);')


def test_a_maybe_kept_folder_is_offered_honestly():
    """Security review 2026-12-08, note 2: a lone kept folder whose
    kept.json says it may be a half-finished install was offered as "the
    data kept from the last install" and picked. kept-data now prints the
    mark (kept_household), and Setup offers such a disk in those words, not
    picked: Start fresh stays the choice, a silent Setup's too."""
    kept = (WIN / "helper" / "KeptData.cs").read_text(encoding="ascii")
    find = kept[kept.index("public static void Find(Output o)"):]
    find = find[: find.index("\n        }\n")]
    assert 'o.Kv("kept_household", KeptName.HouseholdRank(ranks[d]) ? "yes" : "no");' in find
    s = SCRIPT.read_text(encoding="ascii")
    look = _pascal_block(s, "procedure FindKeptData")
    maybe = look[look.index("else if (KeptDir <> '') and (KvValue(Lines, 'kept_household') = 'no') then"):]
    maybe = maybe[: maybe.index("  end\n  else if KeptDir <> '' then")]
    assert "may be a half-finished install" in maybe and "RadioIdentityKept.Enabled := True;" in maybe
    assert "RadioIdentityKept.Checked := True;" not in maybe and "(recommended)" not in maybe
    house = look[look.index("  end\n  else if KeptDir <> '' then"):]
    assert "RadioIdentityKept.Checked := True;" in house
    # Start fresh is the page's own default.
    page = _pascal_block(s, "procedure CreateIdentityPage")
    assert "RadioIdentityFresh.Checked := True;" in page
    # The text under the kept choice can grow: the controls below move.
    assert look.index("LayoutIdentityPage;") < look.index("IdentityChoiceClick(nil);")
    layout = _pascal_block(s, "procedure LayoutIdentityPage")
    assert "IdentityKeptText.AdjustHeight;" in layout and "RadioIdentityFresh.Top := Y;" in layout


def test_an_adopted_kept_folder_left_empty_goes():
    """Item 7 (post-1.5.1): after adopt-kept moved the disk out, the kept
    folder stayed, holding only kept.json. It goes now: kept.json opened in
    the held folder (a plain file, never by path) only when it is all that
    is left, then the folder if empty; anything else and both stay."""
    kept = (WIN / "helper" / "KeptData.cs").read_text(encoding="ascii")
    adopt = kept[kept.index("public static void Adopt("):]
    adopt = adopt[: adopt.index("\n        }\n")]
    # The check and the delete both go through the held folder (review of
    # 262015c01, nit 3): no listing by path.
    assert adopt.index("MoveDisk(kept, distro, full);") < adopt.index("if (KeptName.OnlyNote(HeldFolder.ListNames(kept).ToArray()))") \
        < adopt.index("HeldFolder.OpenFileIn(kept, KeptName.NoteName)") < adopt.index("HeldFolder.DeleteOnClose(note);") \
        < adopt.index("if (HeldFolder.DeleteIfEmpty(kept))")
    assert "OnlyNoteLeft" not in kept and "GetFileSystemEntries" not in kept
    held = (WIN / "helper" / "HeldFolder.cs").read_text(encoding="ascii")
    assert "public static void DeleteOnClose(SafeFileHandle h)" in held
    assert "public static List<string> ListNames(SafeFileHandle h)" in held and "GetFileInformationByHandleEx(h, cls, buf, size)" in held


def test_set_aside_disks_are_houses_only_after_the_adoption():
    """Security review 2026-12-08, note 5: rank 0 (a set-aside house) went
    to any set-aside disk of an install whose record said brought back, an
    earlier half-import of the same install included. Only a disk set aside
    at or after the adoption counts now (UninstallDisk.SetAsideHouse,
    unit-tested); adopt-kept records the time."""
    uninstall = (WIN / "helper" / "Uninstall.cs").read_text(encoding="ascii")
    aside = uninstall[uninstall.index("static string KeepSetAsideDisks("):]
    aside = aside[: aside.index("\n        }\n")]
    assert "bool house = UninstallDisk.SetAsideHouse(UninstallKeptDisk.Adopted, UninstallKeptDisk.AdoptedAt, Path.GetFileName(f));" in aside
    assert "MoveToKept(f, house," in aside
    assert "new KeptDiskFacts(adopted, ledger != null ? ledger.AdoptedAt : null, setupUndo)" in uninstall
    host = (WIN / "host" / "Host.cs").read_text(encoding="ascii")
    assert "UninstallDisk.SetAsidePrefix) + DateTime.UtcNow.ToString(UninstallDisk.TimeFormat, CultureInfo.InvariantCulture)" in host
    ledger = (WIN / "common" / "Ledger.cs").read_text(encoding="ascii")
    assert 'd["adopted_at"] = AdoptedAt;' in ledger and 'l.AdoptedAt = Json.Str(d, "adopted_at");' in ledger


def test_the_program_folder_goes_with_the_uninstall():
    """Item 8 (post-1.5.1): every uninstall left an empty
    C:\\Program Files\\Domovoi. Inno Setup removes {app} only if it made it,
    and a first install that has to restart Windows makes it itself first
    (MakeResumeCopy, in PrepareToInstall, before Inno's own steps); after
    that, every install found it there. [Dirs] now lists {app} with
    uninsalwaysuninstall, and the uninstaller's last step removes it if
    empty."""
    s = SCRIPT.read_text(encoding="ascii")
    dirs = s.split("\n[Dirs]\n", 1)[1].split("\n[", 1)[0]
    assert 'Name: "{app}"; Flags: uninsalwaysuninstall' in dirs
    assert "uninsneveruninstall" not in s
    # The cause: the resume copy makes {app} before Inno's file step.
    copy = _pascal_block(s, "function MakeResumeCopy(")
    assert "MakeResumeDir(ExpandConstant('{app}'), Code)" in copy
    step = _pascal_block(s, "procedure CurUninstallStepChanged")
    post = step[step.index("if CurUninstallStep = usPostUninstall then"): step.index("if CurUninstallStep <> usUninstall then")]
    assert "if RemoveDir(ExpandConstant('{app}')) then" in post
    assert "DelTree(ExpandConstant('{app}')" not in s


def test_firewall_rules_left_get_one_more_try_at_restart():
    """Security review 2026-12-08 (the 98fee41e2 read), note 2: an
    unattended uninstall that leaves Domovoi's firewall rules exits 0 and
    only a log says so. The helper now schedules a one-time startup task
    (FirewallTask, like ProfileTask) that removes them at the next restart
    unless Domovoi is installed again, then deletes itself. The comment in
    UninstallNotice no longer says the exit code tells."""
    uninstall = (WIN / "helper" / "Uninstall.cs").read_text(encoding="ascii")
    case = uninstall[uninstall.index("case UninstallKind.RemoveFirewallRules:"):]
    case = case[: case.index("case UninstallKind.RemoveMediaAccess:")]
    assert "return leftRules == null ? null : leftRules + FirewallRetryAtRestart(o);" in case
    retry = uninstall[uninstall.index("static string FirewallRetryAtRestart("):]
    retry = retry[: retry.index("\n        }\n\n")]
    assert "FirewallTask.RegisterScript(Environment.SystemDirectory)" in retry
    firewall = (WIN / "common" / "Firewall.cs").read_text(encoding="ascii")
    script = firewall[firewall.index("public static string RemoveAtStartupScript()"):]
    script = script[: script.index("\n        }\n")]
    assert script.index("Get-Service -Name") < script.index("RemoveBody()") < script.index("} finally {") < script.index("Unregister-ScheduledTask")
    s = SCRIPT.read_text(encoding="ascii")
    notice = s[s.index("{ A message with a Copy logs button"): s.index("procedure UninstallNotice(")]
    assert "the log and the exit code say" not in notice and "the exit code doesn't" in notice
    doc = DOC.read_text(encoding="utf-8")
    assert "DomovoiRemoveFirewallRules" in doc


def test_the_doc_follow_ups_after_1_5_1():
    """Security's notes on the 1.5.1 docs: the empty house's folder in the
    usual keep-data uninstall has the OLDER name (so not "the newer
    folder"), and a carried /LOG= makes the elevated resumed run write
    <file>-resume.log beside it, so /LOG= belongs in an admin-only folder."""
    doc = DOC.read_text(encoding="utf-8")
    assert "the newer folder of the" not in doc
    assert "the set-aside folder is the only one" in doc
    log = doc[doc.index("`/LOG=file` log goes on in `file-resume.log`"):]
    log = log[: log.index("Windows runs the")]
    assert "point `/LOG=` only at a folder that\nonly administrators can change" in log


def test_a_backup_identity_never_goes_over_a_waiting_disk():
    """Review of 262015c01 (should-fix): a silent /identity=<backup> while
    an adopted disk waited still passed --restore-identity, and DomovoiHost
    would import the brought-back disk, then replace its identity with the
    backup's (the rooms would no longer trust the house). Setup ignores the
    backup then, as it ignores /usekept=, and says why in its log; the job
    step drops it too whenever the import is in place
    (KeptImport.DropRestore, unit-tested)."""
    s = SCRIPT.read_text(encoding="ascii")
    args = _pascal_block(s, "function IdentityJobArgs")
    assert args.index("if UseKeptDir <> '' then") < args.index("else if IdentityBackupFile <> '' then") \
        < args.index("if KeptWaitingNow then") < args.index("Log('House identity backup ") < args.index("' --restore-identity '")
    waiting = _pascal_block(s, "function KeptWaitingNow")
    assert "if KeptLooked then\n    Result := KeptCarryOn" in waiting
    assert "RunHelper(AppHelper, 'kept-data', Lines, Code) and (Code = 0) and (KvValue(Lines, 'carry_on') = 'yes')" in waiting
    steps = (WIN / "helper" / "Steps.cs").read_text(encoding="ascii")
    job = steps[steps.index("public static void WriteJob("):]
    job = job[: job.index("\n        }\n")]
    assert job.index("importInPlace = inPlace;") < job.index("if (KeptImport.DropRestore(restoreIdentity != null, importInPlace))") \
        < job.index("restoreIdentity = null;") < job.index("if (restoreIdentity != null)") < job.index("KeptData.ReadBackup(restoreIdentity)")
    assert job.index("byte[] doc = KeptData.ReadBackup(restoreIdentity);") < job.index("job.RestoreIdentity = Paths.RestoreIdentityFile;")
    common = (WIN / "common" / "KeepIdentity.cs").read_text(encoding="ascii")
    assert "return restoreAsked && inPlace;" in common


def test_the_firewall_task_waits_for_the_firewall_service():
    """Review of 262015c01 (nit): an -AtStartup task can run before the
    firewall service answers; the listing throws, the finally unregisters
    the task, and the one try is wasted. It now starts two minutes after
    startup and tries up to five times, 30 s apart, before it gives up (the
    script is run against stand-ins in windows/tests/Tests.cs)."""
    tasks = (WIN / "common" / "ProfileTask.cs").read_text(encoding="ascii")
    reg = tasks[tasks.index("public static class FirewallTask"):]
    assert reg.index("New-ScheduledTaskTrigger -AtStartup") < reg.index("$trigger.Delay = '\").Append(Firewall.StartupDelay)") < reg.index("Register-ScheduledTask")
    firewall = (WIN / "common" / "Firewall.cs").read_text(encoding="ascii")
    assert 'public const string StartupDelay = "PT2M";' in firewall
    assert "public const int StartupTries = 5, StartupRetrySeconds = 30;" in firewall
    script = firewall[firewall.index("public static string RemoveAtStartupScript()"):]
    script = script[: script.index("\n        }\n")]
    assert script.index("Get-Service -Name") < script.index('"for ($try = 1; ; $try++) {\\n"') < script.index("RemoveBody()") \
        < script.index('"break\\n"') < script.index('") { throw }\\n"') < script.index('"Start-Sleep -Seconds "') < script.index("} finally {")
