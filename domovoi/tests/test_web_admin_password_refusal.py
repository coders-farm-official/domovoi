"""A mistyped admin password typed again into a form (support sessions, the
house identity backup) is about what was typed, not about who is asking.

The refusal carries ``code: "admin_password_mismatch"``, so ``data.js`` opens
no sign-in window and sends nothing again (pinned beside the claim code in
``test_web_approval_code_refusal.py``), and each form says the password isn't
right. "Sign in with the password again first" on the same routes carries no
code and still prompts.

No DB, never ``requires_db``; needs ``node``. The core routes' own answers are
in ``test_support_sessions.py`` and ``test_identity_backup.py``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from domovoi import admin_auth
from web.backend.api import config as web_config

REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS = Path(__file__).with_name("jsx_interact_harness.js")
COMPONENTS = "web/static/components.jsx"

_RIGHT_WORDS = "That password isn’t right."
_STALE = "sign in with the password again first: it needs a password sign-in within the last 5 minutes"

_WRONG = {"status": 403, "message": "403 Forbidden: {}",
          "detail": {"detail": "that password is not right", "code": "admin_password_mismatch"}}
_OLD_SIGN_IN = {"status": 403, "message": _STALE, "detail": {"detail": _STALE}}

_SUPPORT_SCRIPT = r"""
  h.render(); await h.settle(); h.rerender();
  await h.click((e) => e.type === 'button' && e.text === 'Open support session');
  await h.type((e) => e.type === 'input' && e.props.type === 'password', 'mistyped');
  await h.click((e) => e.type === 'button' && e.text === 'Open');
  await h.settle(); h.rerender();
  return { texts: h.text().map(String), calls: h.calls.filter((c) => c.method === 'POST').map((c) => c.path) };
"""

_BACKUP_SCRIPT = r"""
  h.render(); await h.settle(); h.rerender();
  await h.click((e) => e.type === 'button' && e.text === 'Download house identity backup');
  await h.type((e) => e.type === 'input' && e.props.type === 'password', 'mistyped');
  await h.click((e) => e.type === 'button' && e.text === 'Download');
  await h.settle(); h.rerender();
  return { texts: h.text().map(String), calls: h.global('__sent') };
"""


def _support(refusal: dict) -> dict:
    return {
        "files": [COMPONENTS, "web/static/support_session.jsx"],
        "component": "window.SatSupportControl",
        "props": {"s": {"room_id": "kitchen", "status": "online", "support_allowed": True,
                        "support_shell": True, "support_key_pinned": True}},
        "api": {"POST /api/satellites/kitchen/support/open": {"__error": refusal},
                "GET /api/support-sessions/active": {"sessions": []}},
        "script": _SUPPORT_SCRIPT,
    }


def _backup(refusal: dict) -> dict:
    return {
        "files": [COMPONENTS, "web/static/settings.jsx"],
        "component": "IdentityBackup",
        "setup": "var __sent = []; var __refusal = " + json.dumps(refusal) + ";\n"
                 "var apiFetchRaw = (p) => { __sent.push(p); return Promise.reject("
                 "Object.assign(new Error(__refusal.message), __refusal)); };",
        "script": _BACKUP_SCRIPT,
    }


SCENARIOS = {
    "support_wrong": _support(_WRONG),
    "support_stale": _support(_OLD_SIGN_IN),
    "backup_wrong": _backup(_WRONG),
    "backup_stale": _backup(_OLD_SIGN_IN),
}


@pytest.fixture(scope="module")
def ran(tmp_path_factory) -> dict:
    node = shutil.which("node")
    assert node, "node is needed for the dashboard tests"
    spec = tmp_path_factory.mktemp("admin-password") / "scenarios.json"
    spec.write_text(json.dumps(SCENARIOS), encoding="utf-8")
    proc = subprocess.run([node, str(HARNESS), str(REPO_ROOT), f"@{spec}"], capture_output=True, text=True,
                          encoding="utf-8", timeout=180)
    assert proc.returncode == 0, proc.stderr[-4000:]
    out = json.loads(proc.stdout)
    for name, got in out.items():
        assert "__harness_error" not in got, (name, got["__harness_error"])
    return out


@pytest.mark.parametrize("case", ["support_wrong", "backup_wrong"])
def test_the_form_says_the_password_isnt_right(ran, case: str) -> None:
    got = ran[case]
    assert _RIGHT_WORDS in got["texts"]
    assert not any("403" in t for t in got["texts"])
    assert len(got["calls"]) == 1


@pytest.mark.parametrize("case", ["support_stale", "backup_stale"])
def test_an_old_sign_in_still_says_to_sign_in_again(ran, case: str) -> None:
    got = ran[case]
    assert _STALE in got["texts"] and "sign in again" in got["texts"]
    assert _RIGHT_WORDS not in got["texts"]


# ── the dashboard's proxy keeps the code ─────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [admin_auth.WRONG_PASSWORD_CODE, None])
async def test_the_backup_proxy_passes_the_code_on(monkeypatch, code) -> None:
    @asynccontextmanager
    async def scope():
        yield object()

    async def fresh(*_a, **_k):
        return True

    body = {"detail": "that password is not right", **({"code": code} if code else {})}

    async def refused(*_a, **_k):
        return 403, json.dumps(body).encode("utf-8"), {}

    monkeypatch.setattr(web_config, "session_scope", scope)
    monkeypatch.setattr(web_config.admin_auth, "signed_in_recently", fresh)
    monkeypatch.setattr(web_config.admin_auth, "bearer_token", lambda _r: "t")
    monkeypatch.setattr(web_config, "auth_forward_headers", lambda _r: {})
    monkeypatch.setattr(web_config, "post_admin_bytes", refused)
    call = web_config.download_identity_backup(web_config.IdentityBackupRequest(password="x"), object())
    if code:
        r = await call
        assert r.status_code == 403 and json.loads(r.body) == body
    else:
        with pytest.raises(web_config.HTTPException) as e:
            await call
        assert e.value.status_code == 403 and e.value.detail == body["detail"]
