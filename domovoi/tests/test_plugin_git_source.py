"""Plugins from any git host, and Check for updates on click
(domovoi/plugins_runtime/git_source.py, 1.6.0).

DB-free. No network: name lookups are a fake (``net_safety.resolve_host``),
and git reads a local bare repo through :mod:`domovoi.tests.git_fixture`,
which swaps the https link for the bare repo's file address inside the one
function that starts git. Everything else is the real wrapper.
"""

from __future__ import annotations

import ipaddress
import io
import os
import sys
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path

import pytest

from domovoi import egress, net_safety
from domovoi.plugins_runtime import git_source as gs
from domovoi.plugins_runtime import installer
from domovoi.tests import git_fixture as gf

REPO_ROOT = Path(__file__).resolve().parents[2]
needs_git = pytest.mark.skipif(gf.git_binary() is None, reason="git isn't installed here")

LAN_URL = "https://git.example.lan/alex/plug"
PUBLIC_URL = "https://code.example.com/alex/plug"


def _resolver(monkeypatch, table: dict[str, list[str]]) -> list[str]:
    asked: list[str] = []

    def fake(host: str):
        asked.append(host)
        return [ipaddress.ip_address(a) for a in table.get(host, [])]

    monkeypatch.setattr(net_safety, "resolve_host", fake)
    return asked


def _lan_target(host: str = "git.example.lan") -> gs.Target:
    return gs.Target(host, 443, ("192.168.1.20",), True, f"{host}:443:192.168.1.20",
                     "lan", gs.LAN_LABEL.format(host=host))


@dataclass
class Rec:
    slug: str
    version: str
    source_ref: str | None
    install_source: str = "git"
    bundled: bool = False
    status: str = "ok"
    manifest: dict | None = None


# ─── the link ───────────────────────────────────────────────────────────


def test_a_link_is_rebuilt_from_its_parts():
    s = gs.parse_source("https://Git.Example.LAN:443/alex/plug.git/@v1.2.0")
    assert s.url == "https://git.example.lan/alex/plug.git"
    assert (s.host, s.port, s.ref) == ("git.example.lan", 443, "v1.2.0")
    assert gs.parse_source("https://git.example.lan:8443/a/b").url == "https://git.example.lan:8443/a/b"
    assert gs.parse_source("https://[fd00::20]/a/b").url == "https://[fd00::20]/a/b"


def test_a_non_ascii_host_becomes_punycode():
    s = gs.parse_source("https://bücher.example/alex/plug")
    assert s.host == "xn--bcher-kva.example"
    assert s.url == "https://xn--bcher-kva.example/alex/plug"
    assert gs.host_label(s.host, False) == ("unknown", gs.UNKNOWN_HOST_LABEL)


@pytest.mark.parametrize("url", [
    "http://git.example.lan/a/b",
    "ssh://git.example.lan/a/b",
    "git://git.example.lan/a/b",
    "file:///srv/git/a",
    "ext::sh -c touch% /tmp/x",
    "git.example.lan/a/b",
])
def test_https_only(url):
    with pytest.raises(gs.GitSourceError) as ei:
        gs.parse_source(url)
    assert ei.value.code == "source_url_invalid"


@pytest.mark.parametrize("url", [
    "https://alex:hunter2@git.example.lan/a/b",
    "https://tokenvalue@git.example.lan/a/b",
    "https://alex:@git.example.lan/a/b",
])
def test_a_user_or_password_is_refused_and_never_echoed(url):
    with pytest.raises(gs.GitSourceError) as ei:
        gs.parse_source(url)
    assert ei.value.code == "source_url_credentials"
    assert str(ei.value) == gs.CREDENTIALS_SENTENCE
    assert "hunter2" not in str(ei.value) and "tokenvalue" not in str(ei.value)


@pytest.mark.parametrize("url", [
    "-https://git.example.lan/a/b",
    "https://git.example.lan/-upload-pack=x/b",
    "https://git.example.lan/a/b@-v1",
    "https://git.example.lan/a/b@--upload-pack=touch",
    "https://-git.example.lan/a/b",
    "https://git.example.lan/a/b\n@v1",
    "https://git.example.lan/a/b\r",
    "https://git.example.lan/a/b\x00",
    "https://git.example.lan/a b",
    "https://git.example.lan\\@evil.example.com/a/b",
    "https://git.example.lan/a/b?x=1",
    "https://git.example.lan/a/b#frag",
    "https://git.example.lan/a/%2e%2e/b",
    "https://git%2eexample.lan/a/b",
    "https://[fe80::1%25eth0]/a/b",
    "https://git.example.lan/a/../b",
    "https://git.example.lan/",
    "https://git.example.lan/a/b@v1@v2",
    "https://127.1/a/b",
])
def test_odd_links_are_refused(url):
    with pytest.raises(gs.GitSourceError):
        gs.parse_source(url)


@pytest.mark.parametrize("ref,ok", [
    ("v1.2.0", True), ("main", True), ("release/1.x", True), ("v1.0.0+build", True),
    ("-v1", False), ("v1..2", False), ("a@{1}", False), ("a#b", False), ("a~1", False),
    ("a^", False), ("a:b", False), ("a b", False), ("a\x01", False), ("v1.lock", False),
    ("/a", False), ("a/", False), (".a", False), ("a/.b", False), ("x" * 201, False),
    ("ünï", False),
])
def test_ref_allow_list(ref, ok):
    assert gs.valid_ref_name(ref) is ok


def test_source_ref_parses_back_exactly():
    src = gs.parse_source("https://git.example.lan/alex/plug@v1.2.0")
    commit = "a" * 40
    stored = gs.format_source_ref(src, "v1.2.0", commit)
    back = gs.parse_source_ref(stored)
    assert back is not None and back[0] == src and back[1] == commit
    # Anything that doesn't round-trip is not read.
    assert gs.parse_source_ref(stored.upper()) is None
    assert gs.parse_source_ref(f"https://GIT.example.lan/alex/plug@v1.2.0#{commit}") is None
    assert gs.parse_source_ref(f"{src.url}@v1.2.0#nothex") is None
    assert gs.parse_source_ref(f"https://alex:pw@git.example.lan/alex/plug@v1#{commit}") is None


# ─── host classification and the egress decision ────────────────────────


def test_known_unknown_and_lan_labels(monkeypatch):
    _resolver(monkeypatch, {"gitlab.com": ["203.0.113.10"], "code.example.com": ["203.0.113.11"],
                            "git.example.lan": ["192.168.1.20"]})
    with egress.override_policy("always"):
        t = gs.resolve_target(gs.parse_source("https://gitlab.com/alex/plug"))
        assert (t.local, t.label_kind, t.label) == (False, "known", "From GitLab")
        t = gs.resolve_target(gs.parse_source(PUBLIC_URL))
        assert (t.label_kind, t.label) == ("unknown", gs.UNKNOWN_HOST_LABEL)
        t = gs.resolve_target(gs.parse_source(LAN_URL))
        assert t.local and t.label_kind == "lan"
        assert t.label == ("This repo is on your home network (git.example.lan). Install only "
                           "code you trust: it runs on your house.")


def test_a_public_name_answering_a_private_address_is_lan_and_pinned(monkeypatch):
    _resolver(monkeypatch, {"code.example.com": ["10.0.0.5"]})
    with egress.override_policy("always"):
        t = gs.resolve_target(gs.parse_source(PUBLIC_URL))
    assert t.local and t.label_kind == "lan"
    assert t.pin == "code.example.com:443:10.0.0.5"


@pytest.mark.parametrize("answer", [
    ["192.168.1.20", "203.0.113.9"],
    ["203.0.113.9", "fd00::1"],
    ["100.64.0.7", "2001:db8::1"],
])
def test_a_mixed_answer_is_refused(monkeypatch, answer):
    _resolver(monkeypatch, {"code.example.com": answer})
    with egress.override_policy("always"), pytest.raises(gs.GitSourceError) as ei:
        gs.resolve_target(gs.parse_source(PUBLIC_URL))
    assert ei.value.code == "source_mixed_addresses"


@pytest.mark.parametrize("addr", ["100.64.1.2", "::ffff:10.1.2.3", "fd12::3", "fe80::1", "127.0.0.1"])
def test_home_ranges_come_from_net_safety(monkeypatch, addr):
    _resolver(monkeypatch, {"git.example.lan": [addr]})
    with egress.override_policy("always"):
        t = gs.resolve_target(gs.parse_source(LAN_URL))
    assert t.local and not net_safety.is_public_address(ipaddress.ip_address(addr))


@pytest.mark.parametrize("addr", ["0.0.0.0", "::", "224.0.0.1", "ff02::1", "::ffff:0.0.0.0"])
def test_unusable_addresses_are_refused(monkeypatch, addr):
    _resolver(monkeypatch, {"git.example.lan": [addr]})
    with egress.override_policy("always"), pytest.raises(gs.GitSourceError) as ei:
        gs.resolve_target(gs.parse_source(LAN_URL))
    assert ei.value.code == "source_bad_address"


def test_an_ipv6_answer_is_pinned_in_brackets(monkeypatch):
    _resolver(monkeypatch, {"git.example.lan": ["fd00::20"]})
    with egress.override_policy("always"):
        t = gs.resolve_target(gs.parse_source(LAN_URL))
    assert t.pin == "git.example.lan:443:[fd00::20]"
    assert ["-c", "http.curloptResolve=git.example.lan:443:[fd00::20]"] == \
        gs.hardening_config(Path("h"), t.pin)[-2:]


def test_never_refuses_an_internet_host_without_a_lookup(monkeypatch):
    asked = _resolver(monkeypatch, {"code.example.com": ["203.0.113.9"]})
    with egress.override_policy("never"), pytest.raises(gs.GitSourceError) as ei:
        gs.resolve_target(gs.parse_source(PUBLIC_URL))
    assert ei.value.code == "internet_off" and str(ei.value) == egress.TURNED_OFF_REASON
    assert asked == []


def test_never_allows_a_lan_host(monkeypatch):
    _resolver(monkeypatch, {"git.example.lan": ["192.168.1.20"], "nas": ["192.168.1.21"]})
    with egress.override_policy("never"):
        assert gs.resolve_target(gs.parse_source(LAN_URL)).local
        assert gs.resolve_target(gs.parse_source("https://nas/alex/plug")).local
        assert gs.resolve_target(gs.parse_source("https://192.168.1.22/alex/plug")).pin is None


def test_never_refuses_a_local_looking_name_that_answers_public(monkeypatch):
    _resolver(monkeypatch, {"git.example.lan": ["203.0.113.9"]})
    with egress.override_policy("never"), pytest.raises(gs.GitSourceError) as ei:
        gs.resolve_target(gs.parse_source(LAN_URL))
    assert ei.value.code == "internet_off"


def test_sometimes_and_unanswered_allow_the_internet(monkeypatch):
    _resolver(monkeypatch, {"code.example.com": ["203.0.113.9"]})
    for answer in ("sometimes", "", "always"):
        with egress.override_policy(answer):
            assert not gs.resolve_target(gs.parse_source(PUBLIC_URL)).local


# ─── the hardening, exactly ──────────────────────────────────────────────


EXPECTED_C = [
    "credential.helper=", "core.askPass=", "http.emptyAuth=false",
    "protocol.allow=never", "protocol.https.allow=always",
    "http.followRedirects=false", "http.proxy=", "http.sslVerify=true",
    "fetch.uriProtocols=", "transfer.bundleURI=false",
    "core.hooksPath=<hooks>", "core.fsmonitor=false", "core.symlinks=false",
    "core.protectHFS=true", "core.protectNTFS=true",
    "transfer.fsckObjects=true", "fetch.fsckObjects=true",
    "submodule.recurse=false", "fetch.recurseSubmodules=false",
    "gc.auto=0", "maintenance.auto=false", "fetch.writeCommitGraph=false",
    "pack.threads=1", "core.bigFileThreshold=1m", "fetch.unpackLimit=1",
    "core.packedGitLimit=256m", "core.packedGitWindowSize=32m", "core.deltaBaseCacheLimit=16m",
    "http.curloptResolve=git.example.lan:443:192.168.1.20",
]


def _c_values(argv: list[str], hooks: str) -> list[str]:
    out = []
    for i, a in enumerate(argv):
        if a == "-c":
            out.append(argv[i + 1].replace(hooks, "<hooks>"))
    return out


def test_every_hardening_flag_and_env_is_passed(monkeypatch):
    for k in ("http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy",
              "NO_PROXY", "no_proxy", "HTTP_PROXY", "GIT_SSL_NO_VERIFY", "GIT_DIR",
              "GIT_CONFIG_PARAMETERS", "GIT_EXEC_PATH"):
        monkeypatch.setenv(k, "http://proxy.example.com:3128")
    runs: list[tuple[list[str], dict[str, str], Path]] = []

    def fake_exec(argv, env, cwd, **kw):
        runs.append((argv, env, cwd))
        if "init" in argv:
            Path(argv[1].split("=", 1)[1]).mkdir()
            (Path(argv[1].split("=", 1)[1]) / "HEAD").write_text("ref: refs/heads/main\n")
        return gs.GitRun(0, b"", "")

    monkeypatch.setattr(gs, "_exec", fake_exec)
    src = gs.parse_source(LAN_URL + "@v1.0.0")
    gs.list_tags(src, _lan_target())
    git = gs.require_git()
    assert len(runs) == 2
    for argv, env, cwd in runs:
        assert argv[0] == git and os.path.isabs(argv[0])
        assert argv[1] == f"--git-dir={cwd / 'repo.git'}"
        hooks = str(cwd / "hooks")
        assert _c_values(argv, hooks) == EXPECTED_C
        assert {k for k in env if "proxy" in k.lower()} == set()
        assert "GIT_SSL_NO_VERIFY" not in env and "GIT_DIR" not in env
        assert "GIT_CONFIG_PARAMETERS" not in env and "GIT_EXEC_PATH" not in env
        assert env["HOME"] == env["XDG_CONFIG_HOME"] == str(cwd / "home")
        assert env["GIT_CONFIG_NOSYSTEM"] == "1"
        assert env["GIT_CONFIG_GLOBAL"] == os.devnull
        assert env["GIT_CEILING_DIRECTORIES"] == str(cwd)
        assert env["GIT_TERMINAL_PROMPT"] == "0"
        assert env["GIT_ASKPASS"] == "" and env["SSH_ASKPASS"] == ""
        assert env["GIT_LFS_SKIP_SMUDGE"] == "1"
        assert env["GIT_ALLOW_PROTOCOL"] == "https"
        if sys.platform != "win32":
            assert set(env["PATH"].split(":")) <= {"/usr/bin", "/bin", os.path.dirname(git)}
    init_argv, ls_argv = runs[0][0], runs[1][0]
    assert init_argv[-4:] == ["init", "--bare", "--quiet", "--template="]
    assert ls_argv[-4:] == ["ls-remote", "--tags", "--", src.url]


def test_packfile_and_bundle_uris_and_redirects_stay_off():
    c = gs.hardening_config(Path("h"), None)
    pairs = dict(x.split("=", 1) for x in c if x != "-c")
    assert pairs["fetch.uriProtocols"] == ""
    assert pairs["transfer.bundleURI"] == "false"
    assert pairs["http.followRedirects"] == "false"
    assert pairs["http.sslVerify"] == "true"
    assert pairs["protocol.allow"] == "never"
    assert [k for k, v in pairs.items() if k.startswith("protocol.") and v == "always"] == [
        "protocol.https.allow"]


def test_git_missing_says_so(monkeypatch):
    monkeypatch.setattr(gs, "find_git", lambda: None)
    with pytest.raises(gs.GitSourceError) as ei:
        gs.require_git()
    assert str(ei.value) == "git isn't installed on this house."


def test_an_old_git_is_refused_never_run_unpinned(monkeypatch):
    monkeypatch.setattr(gs, "find_git", lambda: "/usr/bin/git")
    monkeypatch.setitem(gs._version_cache, "/usr/bin/git", (2, 34))
    with pytest.raises(gs.GitSourceError) as ei:
        gs.require_git()
    assert ei.value.code == "git_too_old" and "2.37" in str(ei.value)


def test_git_is_found_by_absolute_path_not_path(monkeypatch, tmp_path):
    fake = tmp_path / "git"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(gs, "GIT_CANDIDATES", ("/nowhere/git",))
    assert gs.find_git() is None


# ─── refusals with fixed sentences ───────────────────────────────────────


def _failing_exec(stderr: str):
    def fake_exec(argv, env, cwd, **kw):
        if "init" in argv:
            repo = Path(argv[1].split("=", 1)[1])
            repo.mkdir()
            (repo / "HEAD").write_text("ref: refs/heads/main\n")
            return gs.GitRun(0, b"", "")
        return gs.GitRun(128, b"", stderr)
    return fake_exec


def test_a_login_prompt_reads_the_plain_refusal(monkeypatch):
    monkeypatch.setattr(gs, "_exec", _failing_exec(
        "remote: please sign in at https://evil.example.com/phish \x1b[31m\n"
        "fatal: could not read Username for 'https://git.example.lan': terminal prompts disabled"))
    with pytest.raises(gs.GitSourceError) as ei:
        gs.fetch_archive(gs.parse_source(LAN_URL), _lan_target())
    assert ei.value.code == "source_needs_login"
    assert str(ei.value) == ("This repo needs a login; Domovoi can install only from public "
                             "repos for now.")


def test_the_remotes_words_are_never_shown(monkeypatch, caplog):
    monkeypatch.setattr(gs, "_exec", _failing_exec("remote: VISIT evil.example.com NOW\nfatal: boom"))
    with pytest.raises(gs.GitSourceError) as ei:
        gs.fetch_archive(gs.parse_source(LAN_URL), _lan_target())
    assert "evil" not in str(ei.value) and "VISIT" not in str(ei.value)
    assert "evil" not in caplog.text


def test_stderr_is_capped_and_control_characters_stripped(tmp_path):
    code = "import sys; sys.stderr.write('x' * 9000 + '\\x1b[2J\\x07end')"
    r = gs._exec([sys.executable, "-c", code], dict(os.environ), tmp_path, timeout=30,
                 watch_dir=tmp_path, max_bytes=10**8, max_stdout=10**6)
    assert len(r.stderr) <= gs.STDERR_KEEP_BYTES
    assert "\x1b" not in r.stderr and "\x07" not in r.stderr and r.stderr.endswith("end")


# ─── the caps kill git ───────────────────────────────────────────────────


def test_the_size_cap_kills_the_process_while_it_writes(tmp_path):
    code = ("import time\nf=open('grow','wb')\nwhile True:\n f.write(b'x'*65536); f.flush(); time.sleep(0.01)")
    start = time.monotonic()
    with pytest.raises(gs.GitSourceError) as ei:
        gs._exec([sys.executable, "-c", code], dict(os.environ), tmp_path, timeout=60,
                 watch_dir=tmp_path, max_bytes=1024 * 1024, max_stdout=10**6)
    assert ei.value.code == "source_too_large"
    assert time.monotonic() - start < 30
    size = (tmp_path / "grow").stat().st_size
    time.sleep(0.3)
    assert (tmp_path / "grow").stat().st_size == size  # nothing writes any more


def test_the_time_cap_kills_the_process(tmp_path):
    start = time.monotonic()
    with pytest.raises(gs.GitSourceError) as ei:
        gs._exec([sys.executable, "-c", "import time; time.sleep(60)"], dict(os.environ), tmp_path,
                 timeout=1.0, watch_dir=tmp_path, max_bytes=10**8, max_stdout=10**6)
    assert ei.value.code == "source_timeout"
    assert time.monotonic() - start < 15


def test_the_answer_cap_kills_the_process(tmp_path):
    code = "import sys\nwhile True: sys.stdout.write('a' * 65536); sys.stdout.flush()"
    with pytest.raises(gs.GitSourceError) as ei:
        gs._exec([sys.executable, "-c", code], dict(os.environ), tmp_path, timeout=60,
                 watch_dir=tmp_path, max_bytes=10**9, max_stdout=256 * 1024)
    assert ei.value.code == "source_answer_too_large"


def _process_alive(pid: int) -> bool:
    """Whether ``pid`` still runs (a zombie counts as gone). A process that
    exits between the /proc check and the read is gone too: CI's ca7ad8d93
    run failed on exactly that, ProcessLookupError out of the read."""
    status = Path(f"/proc/{pid}/status")
    try:
        if status.exists():
            return "State:\tZ" not in status.read_text()
    except (ProcessLookupError, FileNotFoundError):
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_a_process_gone_between_the_check_and_the_read_counts_as_gone(monkeypatch):
    """The race forced: /proc/<pid>/status exists, then reading it raises
    ESRCH (the process just went). Before, the helper raised."""
    monkeypatch.setattr(Path, "exists", lambda self: True)

    def gone(self, *a, **kw):
        raise ProcessLookupError(3, "No such process")

    monkeypatch.setattr(Path, "read_text", gone)
    assert _process_alive(424242) is False


@pytest.mark.skipif(sys.platform == "win32", reason="process groups: POSIX")
def test_the_whole_process_tree_is_killed(tmp_path):
    code = ("import subprocess, sys, time\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "open('child', 'w').write(str(p.pid))\n"
            "time.sleep(60)")
    with pytest.raises(gs.GitSourceError):
        gs._exec([sys.executable, "-c", code], dict(os.environ), tmp_path, timeout=2.0,
                 watch_dir=tmp_path, max_bytes=10**8, max_stdout=10**6)
    pid = int((tmp_path / "child").read_text())
    end = time.monotonic() + 3
    while _process_alive(pid) and time.monotonic() < end:
        time.sleep(0.05)
    assert not _process_alive(pid)


def test_work_folders_are_removed_and_swept(monkeypatch, tmp_path):
    root = tmp_path / "domovoi-git"
    monkeypatch.setattr(gs, "_workdir_root", lambda: root)
    old = root / "w-left-by-a-kill"
    root.mkdir(mode=0o700)
    os.chmod(root, 0o700)
    old.mkdir()
    os.utime(old, (time.time() - 2 * gs.WORKDIR_SWEEP_AGE_SEC,) * 2)
    fresh = root / "w-running-now"
    fresh.mkdir()
    monkeypatch.setattr(gs, "_exec", _failing_exec("fatal: boom"))
    with pytest.raises(gs.GitSourceError):
        gs.fetch_archive(gs.parse_source(LAN_URL), _lan_target())
    assert sorted(p.name for p in root.iterdir()) == ["w-running-now"]


# ─── a real local bare repo ──────────────────────────────────────────────

MANIFEST = b'[plugin]\nslug = "demo"\nversion = "1.0.0"\n'


@pytest.fixture
def repo(tmp_path, monkeypatch):
    work = gf.make_work(tmp_path / "work", {
        "domovoi-plugin.toml": MANIFEST,
        "pkg/a.py": b"A = 1\n",
        "skipped.txt": b"left out by export-ignore\n",
        "ident.txt": b"$Id$\n",
        ".gitattributes": b"skipped.txt export-ignore\nident.txt ident eol=crlf\n",
    })
    gf.tag(work, "v1.0.0")
    bare = gf.bare_clone(work, tmp_path / "bare.git")
    calls = gf.serve_locally(monkeypatch, LAN_URL, bare)
    monkeypatch.setattr(gs, "_workdir_root", lambda: tmp_path / "tmp" / "domovoi-git")
    return work, bare, calls


def _names(data: bytes) -> dict[str, bytes]:
    zf = zipfile.ZipFile(io.BytesIO(data))
    return {i.filename: zf.read(i) for i in zf.infolist() if not i.is_dir()}


@needs_git
def test_fetch_a_tag_from_a_bare_repo(repo):
    work, _bare, calls = repo
    f = gs.fetch_archive(gs.parse_source(LAN_URL + "@v1.0.0"), _lan_target())
    assert f.commit == gf.head(work) and (f.ref, f.ref_kind) == ("v1.0.0", "tag")
    files = _names(f.data)
    assert files["plugin/domovoi-plugin.toml"] == MANIFEST
    # The tree's attributes are cancelled: nothing left out, nothing rewritten.
    assert files["plugin/skipped.txt"] == b"left out by export-ignore\n"
    assert files["plugin/ident.txt"] == b"$Id$\n"
    assert not any(".git/" in n or n.endswith("/.git") for n in files)
    assert f.source_ref == f"{LAN_URL}@v1.0.0#{f.commit}"
    assert f.preview()["commit"] == f.commit and f.preview()["label_kind"] == "lan"
    # Every run named the temp repo and passed `--` before the link.
    for argv, _env in calls:
        assert argv[1].startswith("--git-dir=")
        if LAN_URL in argv:
            assert argv[argv.index(LAN_URL) - 1] == "--"
    zf = zipfile.ZipFile(io.BytesIO(f.data))
    installer.validate_zip_safety(zf)


@needs_git
def test_no_ref_is_the_default_branch(repo):
    work, _bare, _calls = repo
    f = gs.fetch_archive(gs.parse_source(LAN_URL), _lan_target())
    assert (f.ref, f.ref_kind, f.commit) == ("main", "branch", gf.head(work))


@needs_git
def test_an_annotated_tag_is_its_commit(repo, tmp_path):
    work, bare, _ = repo
    commit = gf.commit_files(work, {"pkg/b.py": b"B = 2\n"})
    gf.tag(work, "v1.1.0", annotated=True)
    gf.push_all(work, bare)
    f = gs.fetch_archive(gs.parse_source(LAN_URL + "@v1.1.0"), _lan_target())
    assert f.commit == commit
    tags = gs.list_tags(gs.parse_source(LAN_URL), _lan_target())
    assert tags["v1.1.0"] == commit  # the peeled line, not the tag object


@needs_git
@pytest.mark.parametrize("ref", ["0" * 40, "refs/pull/1/head", "pull/1/head", "nope"])
def test_only_a_branch_or_tag_of_the_repo(repo, ref):
    work, bare, _ = repo
    if ref == "0" * 40:
        ref = gf.head(work)
    with pytest.raises(gs.GitSourceError) as ei:
        gs.fetch_archive(gs.parse_source(f"{LAN_URL}@{ref}"), _lan_target())
    assert ei.value.code == "source_ref_not_branch_or_tag"


@needs_git
@pytest.mark.parametrize("target", ["a.txt", "../../outside"])
def test_links_in_the_tree_are_refused_by_staging(repo, target):
    work, bare, _ = repo
    gf.add_symlink(work, "link", target)
    gf.tag(work, "v1.0.1")
    gf.push_all(work, bare)
    f = gs.fetch_archive(gs.parse_source(LAN_URL + "@v1.0.1"), _lan_target())
    with pytest.raises(installer.InstallError) as ei:
        installer.validate_zip_safety(zipfile.ZipFile(io.BytesIO(f.data)))
    assert ei.value.code == "zip_symlink"


@needs_git
def test_a_link_to_a_folder_is_refused_by_staging(repo):
    work, bare, _ = repo
    gf.add_symlink(work, "pkgdir", "pkg")
    gf.tag(work, "v1.0.2")
    gf.push_all(work, bare)
    f = gs.fetch_archive(gs.parse_source(LAN_URL + "@v1.0.2"), _lan_target())
    with pytest.raises(installer.InstallError) as ei:
        installer.validate_zip_safety(zipfile.ZipFile(io.BytesIO(f.data)))
    assert ei.value.code == "zip_symlink"


@needs_git
def test_object_sizes_are_held_before_inflating(repo, monkeypatch):
    work, bare, _ = repo
    gf.commit_files(work, {"big.bin": b"\0" * (3 * 1024 * 1024)})
    gf.tag(work, "v2.0.0")
    gf.push_all(work, bare)
    monkeypatch.setattr(installer, "MAX_ZIP_BYTES", 1024 * 1024)
    archived: list[list[str]] = []
    real = gs._exec

    def spy(argv, env, cwd, **kw):
        if "archive" in argv:
            archived.append(argv)
        return real(argv, env, cwd, **kw)
    monkeypatch.setattr(gs, "_exec", spy)
    with pytest.raises(gs.GitSourceError) as ei:
        gs.fetch_archive(gs.parse_source(LAN_URL + "@v2.0.0"), _lan_target())
    assert ei.value.code == "source_too_large"
    assert archived == []  # stopped before git archive unpacked anything


# ─── Check for updates ───────────────────────────────────────────────────


def _rec(version="1.0.0", ref="v1.0.0", commit="a" * 40):
    return Rec("demo", version, f"{LAN_URL}@{ref}#{commit}")


def test_judge_update_available_up_to_date_and_non_semver():
    src = gs.parse_source(LAN_URL + "@v1.0.0")
    tags = {"v1.0.0": "a" * 40, "v1.2.0": "b" * 40, "latest": "c" * 40, "v9-final": "d" * 40}
    u = gs.judge(_rec(), src, "a" * 40, tags)
    assert (u["state"], u["latest"], u["tag"], u["commit"]) == ("update_available", "1.2.0", "v1.2.0", "b" * 40)
    assert u["source_url"] == f"{LAN_URL}@v1.2.0"
    assert gs.judge(_rec(), src, "a" * 40, {"v1.0.0": "a" * 40, "nightly": "e" * 40})["state"] == "up_to_date"
    # Pre-releases count only for a pre-release install.
    assert gs.judge(_rec(), src, "a" * 40, {"v1.0.0": "a" * 40, "v2.0.0-rc.1": "f" * 40})["state"] == "up_to_date"


def test_judge_by_commit_and_a_moved_tag():
    src = gs.parse_source(LAN_URL + "@v1.0.0")
    u = gs.judge(_rec(), src, "a" * 40, {"v1.0.0": "9" * 40})
    assert u["state"] == "tag_moved"
    assert u["tag_moved"] == ("The tag v1.0.0 now points to a different commit than the one "
                              "installed. Someone changed the repo after you installed.")
    u = gs.judge(_rec(), src, "a" * 40, {"v1.0.0": "9" * 40, "v1.1.0": "8" * 40})
    assert u["state"] == "update_available" and "tag_moved" in u
    # A newer version tag on the very commit installed offers nothing.
    assert gs.judge(_rec(), src, "a" * 40, {"v1.0.0": "a" * 40, "v1.1.0": "a" * 40})["state"] == "up_to_date"


def test_ls_remote_answers_are_data():
    sha = "1" * 40
    out = "\n".join([
        f"{sha}\trefs/tags/v1.0.0",
        f"{'2' * 40}\trefs/tags/v1.1.0",
        f"{'3' * 40}\trefs/tags/v1.1.0^{{}}",
        f"{sha}\trefs/tags/-v9.0.0",
        f"{sha}\trefs/tags/v9.9.9\x1b[2J",
        f"{sha}\trefs/tags/{'x' * 300}",
        f"{sha}\trefs/heads/v8.0.0",
        "garbage line",
    ]).encode()
    assert gs.parse_ls_remote(out) == {"v1.0.0": sha, "v1.1.0": "3" * 40}
    many = "\n".join(f"{sha}\trefs/tags/v0.0.{i}" for i in range(gs.MAX_TAGS + 1)).encode()
    with pytest.raises(gs.GitSourceError):
        gs.parse_ls_remote(many)


@needs_git
def test_check_one_against_a_bare_repo(repo, monkeypatch):
    work, bare, _ = repo
    installed = gf.head(work)
    newer = gf.commit_files(work, {"pkg/c.py": b"C = 3\n"})
    gf.tag(work, "v1.3.0", annotated=True)
    gf.tag(work, "not-a-version")
    gf.push_all(work, bare)
    _resolver(monkeypatch, {"git.example.lan": ["192.168.1.20"]})
    with egress.override_policy("never"):  # a LAN repo is still asked
        u = gs.check_one(_rec(commit=installed))
    assert (u["state"], u["latest"], u["commit"]) == ("update_available", "1.3.0", newer)
    with egress.override_policy("always"):
        assert gs.check_one(_rec(version="1.3.0", ref="v1.3.0", commit=newer))["state"] == "up_to_date"


def test_check_one_under_never_for_an_internet_repo(monkeypatch):
    asked = _resolver(monkeypatch, {"code.example.com": ["203.0.113.9"]})

    def no_git(*a, **k):
        raise AssertionError("git must not run")
    monkeypatch.setattr(gs, "_exec", no_git)
    with egress.override_policy("never"):
        u = gs.check_one(Rec("demo", "1.0.0", f"{PUBLIC_URL}@v1.0.0#{'a' * 40}"))
    assert u["state"] == "internet_off" and u["reason"] == egress.TURNED_OFF_REASON
    assert asked == []


def test_check_all_one_at_a_time_under_one_deadline(monkeypatch):
    seen: list[str] = []

    def fake_check(rec, *, timeout):
        seen.append(rec.slug)
        time.sleep(0.05)
        return {"slug": rec.slug, "origin": "git", "state": "up_to_date"}

    monkeypatch.setattr(gs, "check_one", fake_check)
    recs = [Rec(f"p{i}", "1.0.0", f"https://h{i % 2}.example.lan/a/b@v1#{'a' * 40}") for i in range(4)]
    out = gs.check_many(recs, deadline_sec=1.12)
    assert seen == sorted(seen, key=lambda s: (int(s[1:]) % 2, s))  # grouped by host
    assert [out[s]["state"] for s in seen] == ["up_to_date"] * len(seen)
    late = [s for s, u in out.items() if u["state"] == "not_checked"]
    assert all(out[s]["reason"] == "time ran out" for s in late)


async def test_a_second_check_while_one_runs_is_refused(monkeypatch):
    import asyncio

    started = asyncio.Event()
    release = asyncio.Event()

    async def slow(name, func, *a, **k):
        started.set()
        await release.wait()
        return {}

    monkeypatch.setattr("domovoi.executors.run", slow)
    monkeypatch.setattr(gs, "_lock", None)
    first = asyncio.create_task(gs.run_checks([]))
    await started.wait()
    with pytest.raises(gs.CheckRunning):
        await gs.run_checks([])
    release.set()
    await first


# ─── never automatic ─────────────────────────────────────────────────────


def test_nothing_checks_plugins_by_itself():
    """No worker, timer or boot step asks about plugin updates (owner
    decision 2026-12-09): the only callers are the admin routes."""
    import inspect

    from domovoi import main

    src = inspect.getsource(main)
    assert "PluginUpdateChecker" not in src
    assert not (REPO_ROOT / "domovoi" / "workers" / "plugin_update_check.py").exists()
    for path in (REPO_ROOT / "domovoi").rglob("*.py"):
        if "tests" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        for call in ("CHECKER.run(", "run_checks(", "check_many("):
            if call in text:
                assert path.name in ("update_check.py", "git_source.py"), (path, call)


def test_reading_the_answers_contacts_nothing(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from domovoi.plugins_runtime import update_check as uc

    def boom(*a, **k):
        raise AssertionError("no git and no request on a read")
    monkeypatch.setattr(gs, "_exec", boom)
    monkeypatch.setattr(uc.egress, "async_client", boom)
    monkeypatch.setattr(gs, "RESULTS", {})
    monkeypatch.setattr(uc, "CHECKER", uc.Checker())
    recs = [Rec("demo", "1.0.0", f"{LAN_URL}@v1.0.0#{'a' * 40}"),
            Rec("weather", "1.0.0", "https://github.com/acme/weather@v1.0.0", install_source="github")]

    async def fake_records():
        return recs
    monkeypatch.setattr(uc, "_records", fake_records)
    monkeypatch.setattr(uc, "plugin_details_visible", _yes)
    app = FastAPI()
    app.include_router(uc.update_check_router)
    body = TestClient(app).get("/v1/plugins/updates").json()
    assert body["plugins"]["demo"]["state"] == "not_checked"
    assert body["plugins"]["weather"]["state"] == "not_checked"
    assert "interval_sec" not in body


async def _yes(_request):
    return True


def test_the_badge_appears_only_after_a_check_and_says_when():
    src = (REPO_ROOT / "web" / "static" / "plugins.jsx").read_text(encoding="utf-8")
    badge = src[src.index("const UpdateBadge"):src.index("const GitUpdatePanel")]
    assert "u.state === 'update_available'" in badge and "u.state === 'tag_moved'" in badge
    assert "typeof u.checked_at !== 'number'" in badge
    assert "checked {checkedAgo(u.checked_at)}" in badge
    assert "today at ${hhmm}" in src
    assert "once a day" not in src and "daily check" not in src


# ─── review fixes (2026-12-09) ───────────────────────────────────────────


@pytest.mark.parametrize("url,canonical", [
    ("https://GitHub.com/acme/plug", "https://github.com/acme/plug"),
    ("https://github.com:443/acme/plug@v1.2.0", "https://github.com/acme/plug@v1.2.0"),
    ("https://github.com./acme/plug.git", "https://github.com/acme/plug.git"),
    ("https://\uff47\uff49\uff54\uff48\uff55\uff42.com/acme/plug", "https://github.com/acme/plug"),
    ("https://WWW.github.com/acme/plug", "https://github.com/acme/plug"),
])
def test_every_spelling_of_github_takes_the_github_path(url, canonical):
    assert installer._route_link(url) == ("github", canonical)


@pytest.mark.parametrize("url", [
    "https://github.com/acme/plug@v1+build",
    "https://github.com:8443/acme/plug",
    "https://github.com/acme/plug/tree/main",
])
def test_a_github_link_that_cant_be_canonical_is_refused_not_sent_to_git(url):
    with pytest.raises(installer.InstallError) as ei:
        installer._route_link(url)
    assert ei.value.code == "github_url_invalid"


def test_other_hosts_take_the_git_path():
    assert installer._route_link("https://gitlab.com/acme/plug")[0] == "git"


async def test_the_git_wrapper_refuses_a_github_host_itself():
    with pytest.raises(gs.GitSourceError) as ei:
        await gs.fetch("https://GitHub.com/acme/plug")
    assert ei.value.code == "github_url_invalid"


async def test_a_github_plugin_is_not_upgraded_from_another_host(monkeypatch):
    @dataclass
    class Row:
        slug: str = "weather"
        install_source: str = "github"
        bundled: bool = False

    async def get_plugin(slug):
        return Row()

    async def no_freeze(_op):
        return None

    def no_git(*a, **k):
        raise AssertionError("git must not run")

    class Req:
        headers = {"content-type": "application/json"}

        async def json(self):
            return {"source_url": "https://gitlab.com/acme/weather@v2.0.0"}

    monkeypatch.setattr(installer.reg, "get_plugin", get_plugin)
    monkeypatch.setattr(installer, "_require_unfrozen", no_freeze)
    monkeypatch.setattr(gs, "_exec", no_git)
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as http:
        await installer.api_upgrade(Req(), "weather")
    assert http.value.detail["error"]["code"] == "source_change"
    assert "uninstall it" in http.value.detail["error"]["message"]


def test_the_work_root_is_domovois_own(monkeypatch, tmp_path):
    monkeypatch.setattr(installer, "staging_root", lambda: tmp_path / "plugins" / ".staging")
    root = gs._safe_root()
    assert root == tmp_path / "plugins" / ".git-work" and root.is_dir()
    if os.name == "posix":
        assert (root.stat().st_mode & 0o777) == 0o700


@pytest.mark.skipif(os.name != "posix", reason="owner and mode: POSIX")
def test_a_work_root_open_to_others_is_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(installer, "staging_root", lambda: tmp_path / "plugins" / ".staging")
    root = tmp_path / "plugins" / ".git-work"
    root.mkdir(parents=True)
    os.chmod(root, 0o777)
    with pytest.raises(gs.GitSourceError) as ei:
        gs._safe_root()
    assert ei.value.code == "source_workdir_unsafe"


def test_a_work_root_that_is_a_link_is_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(installer, "staging_root", lambda: tmp_path / "plugins" / ".staging")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / "plugins").mkdir()
    try:
        (tmp_path / "plugins" / ".git-work").symlink_to(elsewhere, target_is_directory=True)
    except OSError:
        pytest.skip("can't make a symlink here")
    with pytest.raises(gs.GitSourceError) as ei:
        gs._safe_root()
    assert ei.value.code == "source_workdir_unsafe"
    assert gs.sweep_workdirs(max_age=0) == 0  # a link is never swept through


def test_port_zero_is_refused_and_the_pin_port_is_the_links():
    with pytest.raises(gs.GitSourceError):
        gs.parse_source("https://git.example.lan:0/alex/plug")
    s = gs.parse_source("https://git.example.lan:8443/alex/plug")
    assert s.port == 8443 and s.url == "https://git.example.lan:8443/alex/plug"


@needs_git
def test_one_blob_named_by_many_paths_counts_per_path(repo, monkeypatch):
    work, bare, _ = repo
    blob = gf._git(work, "hash-object", "-w", "--stdin", stdin=b"x" * (100 * 1024))
    for i in range(40):
        gf._git(work, "update-index", "--add", "--cacheinfo", f"100644,{blob},copies/c{i}.txt")
    gf._git(work, "commit", "--quiet", "-m", "copies")
    gf.tag(work, "v3.0.0")
    gf.push_all(work, bare)
    monkeypatch.setattr(installer, "MAX_EXTRACTED_BYTES", 1024 * 1024)
    archived: list[list[str]] = []
    real = gs._exec

    def spy(argv, env, cwd, **kw):
        if "archive" in argv:
            archived.append(argv)
        return real(argv, env, cwd, **kw)
    monkeypatch.setattr(gs, "_exec", spy)
    with pytest.raises(gs.GitSourceError) as ei:
        gs.fetch_archive(gs.parse_source(LAN_URL + "@v3.0.0"), _lan_target())
    assert ei.value.code == "source_too_large"
    assert archived == []


def test_git_gets_a_memory_limit_on_linux(monkeypatch):
    import types

    calls = []
    fake = types.SimpleNamespace(RLIMIT_AS=9, prlimit=lambda pid, which, lim: calls.append((pid, which, lim)))
    monkeypatch.setitem(sys.modules, "resource", fake)
    monkeypatch.setattr(gs.sys, "platform", "linux")
    gs._limit_memory(1234)
    assert calls == [(1234, 9, (gs.GIT_ADDRESS_SPACE_BYTES, gs.GIT_ADDRESS_SPACE_BYTES))]


def test_work_folders_are_swept_at_start(monkeypatch, tmp_path):
    import inspect

    from domovoi import main

    root = tmp_path / "git-work"
    root.mkdir()
    (root / "w-left").mkdir()
    monkeypatch.setattr(gs, "_workdir_root", lambda: root)
    gs.sweep_at_start()
    assert list(root.iterdir()) == []
    src = inspect.getsource(main.lifespan)
    assert "git_source.sweep_at_start()" in src
    assert src.index("git_source.sweep_at_start()") < src.index("yield")


def test_an_answer_for_another_link_is_not_shown(monkeypatch):
    old = Rec("demo", "1.0.0", f"{LAN_URL}@v1.0.0#{'a' * 40}")
    monkeypatch.setattr(gs, "RESULTS", {"demo": {"slug": "demo", "origin": "git", "installed": "1.0.0",
                                                 "source_ref": old.source_ref,
                                                 "state": "update_available"}})
    assert gs.view([old])["demo"]["state"] == "update_available"
    moved = Rec("demo", "1.0.0", f"https://git.example.lan/bob/plug@v1.0.0#{'b' * 40}")
    assert gs.view([moved])["demo"]["state"] == "not_checked"


def test_the_check_labels_the_host_as_the_install_did(monkeypatch):
    _resolver(monkeypatch, {"code.example.com": ["10.0.0.5"]})
    monkeypatch.setattr(gs, "list_tags", lambda src, target, timeout: {"v1.0.0": "a" * 40})
    with egress.override_policy("always"):
        u = gs.check_one(Rec("demo", "1.0.0", f"{PUBLIC_URL}@v1.0.0#{'a' * 40}"))
    assert u["host_label_kind"] == "lan"  # resolved, as on the trust screen


async def test_check_all_runs_in_its_own_single_worker(monkeypatch):
    from domovoi import executors

    seen = []

    async def fake_run(name, func, *a, **k):
        seen.append(name)
        return {}

    monkeypatch.setattr(executors, "run", fake_run)
    monkeypatch.setattr(gs, "_lock", None)
    await gs.run_checks([])
    assert seen == ["plugin-checks"] and executors.POOL_SIZES["plugin-checks"] == 1


# ─── one status for "internet off" on every install path (F3) ────────────


@pytest.mark.parametrize("link", ["https://github.com/acme/plug@v1.0.0",
                                  "https://codeberg.org/acme/plug@v1.0.0"])
async def test_internet_off_is_409_on_the_github_and_the_git_path(monkeypatch, link):
    from fastapi import HTTPException

    async def no_freeze(_op):
        return None

    def no_network(*a, **k):
        raise AssertionError("nothing may be contacted")

    class Req:
        headers = {"content-type": "application/json"}

        async def json(self):
            return {"source_url": link}

    monkeypatch.setattr(installer, "_require_unfrozen", no_freeze)
    monkeypatch.setattr(installer.egress, "async_client", no_network)
    monkeypatch.setattr(gs, "_exec", no_network)
    with egress.override_policy("never"), pytest.raises(HTTPException) as http:
        await installer.api_install(Req())
    assert http.value.status_code == 409
    assert http.value.detail["error"]["code"] == "internet_off"


async def test_internet_off_is_409_for_a_release_zip_and_for_pip():
    from domovoi.plugins_runtime import update_check

    with egress.override_policy("never"):
        with pytest.raises(installer.InstallError) as ei:
            await update_check.download_release_asset("https://github.com/acme/plug@v1.2.0", "plug")
        assert (ei.value.code, ei.value.status) == ("internet_off", 409)
        err = installer._pip_offline_error("ERROR: No matching distribution found for requests==2.0")
        assert err is not None and (err.code, err.status) == ("internet_off", 409)
