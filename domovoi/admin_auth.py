"""Admin authentication — the v1 lightweight model (design §7.2/§7.3,
V1 scope amendment).

Shared by BOTH processes (core :6370 and web :6369): every primitive
here works against the same Postgres ``admin_auth`` / ``admin_sessions``
tables, so a token minted by the web dashboard's login endpoint
authorizes gated routes on the core too. The module deliberately never
imports ``domovoi.plugins_runtime`` — the web process must stay outside
the plugin runtime (design §5.1).

The model, in one paragraph: first boot writes an 8-word **setup code**
to ``~/.domovoi/setup-code.txt`` (mode 0600, valid for
:data:`SETUP_CODE_TTL_SEC`) — proof of possession of the server. The code
is printed only when the core's stdout is a terminal
(:func:`stdout_is_terminal`); under a service manager stdout is the
journal, so the log says where the code is, never what it is.
``POST /api/auth/setup`` requires that code, hashes the chosen password
with **argon2id**, and deletes the code file.
``POST /api/auth/login`` verifies the password (behind a per-source
exponential backoff that counts the attempt BEFORE the verify) and mints
a 256-bit bearer token of which only the sha256 is stored. A session
**ends after :data:`SESSION_IDLE_TIMEOUT_MIN` (1 hour) without an admin
action** — a write that passed an admin write gate with the Bearer
(:func:`is_admin_activity`); reads, polls, sockets and resumes never
count — under a **90-day absolute cap**. Mutating admin
endpoints accept ONLY ``Authorization: Bearer`` — the ``SameSite=Strict``
cookie set at login is a secret of its own, never the Bearer
(:func:`issue_session_cookie`): it lets plain GET page loads render
authenticated state (CSRF: a cross-site POST carries nothing that
authorizes it), and inside the reload window — the idle hour, counted
from the session's last admin action — lets the page that holds it take
its Bearer back (``POST /api/auth/resume``: same origin,
``X-Requested-With``; :func:`resume_session`). The cookie itself
authorizes no mutation anywhere. Changing the password
revokes every other session.
A forgotten password is reset with a one-time code
(:mod:`domovoi.admin_reset`); ``python -m domovoi.main --reset-admin`` arms
one, and only on a house never set up (or a Mac) clears the credential +
sessions and regenerates the setup code.

Three gates, from weakest to strongest:

* :func:`require_device` — the **device tier**: a valid
  ``X-Device-Token`` (the per-household token in
  ``household_device_tokens``, mirrored to ``~/.domovoi/device-token.txt``
  by :func:`ensure_device_token` at boot) OR an admin Bearer. Keeps the
  pre-setup LAN grace so a fresh install still works before setup. The
  token is an eight-word phrase (:func:`generate_device_token`, 64 bits)
  a person can read out to a phone across the room; wrong ones are
  charged an exponential per-source backoff
  (:data:`DEVICE_TOKEN_BACKOFF`) and the pair of those is what makes 64
  bits enough. An admin may replace it with any printable-ASCII string of
  12 characters or more (:func:`validate_custom_device_token`,
  :func:`set_device_token`), which is stored VERBATIM. A presented token
  matches the stored one exactly, or — only when the stored token is
  itself canonical, which a generated phrase and a 64-hex token from an
  older install both are — by its canonical form
  (:func:`normalize_device_token`), so typing a phrase back stays
  forgiving about case, spaces and underscores.
  :func:`require_device_read` is its read-only half: it also takes the
  dashboard cookie and a ``?device_token=`` query, neither of which may
  authorize a change. :func:`require_device_media` is the same gate for
  the routes a page loads BY URL (thumbnails, streams, raw serves,
  downloads), and the only one that also takes the read-only **media
  cookie** (:func:`issue_media_cookie`, GET/HEAD only).
* :func:`require_admin_mutation` / :func:`require_admin_read` — the
  **admin tier**: Bearer (or cookie for reads). Keeps the pre-setup grace.
* :func:`require_admin_security` — the **security tier** (config write,
  service restart, satellite code push, pairing preseed/reset, satellite
  delete, device-token rotation, an HTTP-opened drop-in): Bearer-only and
  **fails closed** with 501 until an admin password exists, exactly like
  plugin management. ``--reset-admin`` therefore reopens only the daily
  surface — and not the live microphone: the phone drop-in socket takes
  :func:`check_live_mic_websocket`, the device tier with no pre-setup
  grace (CORE-14).

Beside them sits one narrow machine-to-machine gate:
:func:`require_chat_callback`, which guards the endpoint the chat agent's
sandboxed proxy tools call back on. It takes neither tier's credential —
the tools hold a per-boot secret this process generated into their source.

DEFERRED (documented hardening backlog, scope amendment): TLS /
fingerprint pinning. v1 admin flows run over plain LAN HTTP.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, HTTPException, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from domovoi import host_kind, web_hop
from domovoi.config import ADMIN_IDLE_TIMEOUT_MIN, ADMIN_RELOAD_WINDOW_MAX_MIN
from domovoi.db.session import session_scope
from domovoi.transport_guard import origin_allowed

log = logging.getLogger(__name__)

# ─── Tunables (module constants; tests monkeypatch these) ─────────────────

# The idle timeout (2026-11-16: a dashboard tab left open all night was
# still admin in the morning and updated the server with no password). A
# session ends this long after its last ADMIN ACTION — a write that passed
# an admin write gate with the session's Bearer (:func:`is_admin_activity`).
# Nothing a page does by itself counts: status and health polls, the
# version check, the state socket, a reload taking its sign-in back. One
# number, in domovoi/config.py; the dashboard reads it off the auth
# answers (``idle_timeout_min``) and says it in words.
#
# It replaces the 30-day sliding expiry, which an hour of idleness always
# beats: a session can only reach 30 days by acting at least once an hour
# for 30 days. ``expires_at`` is now the idle deadline itself.
SESSION_IDLE_TIMEOUT_MIN = ADMIN_IDLE_TIMEOUT_MIN
# Absolute cap on a session's life: however often it is used, a token
# minted more than this long ago is refused and its idle deadline never
# extends past ``created_at + SESSION_MAX_AGE_DAYS``.
SESSION_MAX_AGE_DAYS = 90
# How far in the FUTURE a session's last-activity stamp may sit and still
# count. All the stamps and every comparison use the database's own clock
# (``now()``), so the two processes, the phones and the browsers can never
# disagree about an hour; the only skew left is that clock stepping BACK
# after a stamp. A stamp further ahead than this is refused rather than
# trusted: otherwise a step back of a day would keep an idle session alive
# for a day. The slack is what an NTP correction looks like.
SESSION_CLOCK_SLACK_SEC = 60.0
# A dead session's row is deleted at the next sign-in once it has been
# dead this long. The day in between lets a tab that idled out still be
# told "signed out after an hour without admin activity" rather than
# "your sign-in has ended" (:func:`session_end_reason`).
SESSION_PRUNE_AFTER_DAYS = 1
# The setup code is single-use AND time-boxed: a code file older than this
# is refused by ``verify_setup_code`` and replaced by the next core boot
# (with a fresh banner when the core runs in a terminal). Sized to the day
# the box was first booted — regeneration happens only at boot, so a
# shorter window on a headless server would just mean more restarts.
SETUP_CODE_TTL_SEC = 24 * 3600.0
# Failed-login backoff: 1 s doubling per failure, capped at 5 min (§7.3).
BACKOFF_BASE_SEC = 1.0
BACKOFF_CAP_SEC = 300.0
# How many WRONG household device tokens a source may present before the
# same doubling backoff starts charging it. A real household trips this
# without malice: a browser or phone still holding a rotated token fires
# several requests in parallel, and every one of them is a failure, so
# charging from the first would put the person who is about to paste the
# right phrase behind a wait they did nothing to earn. After the grace the
# doubling is the same 1 s → 5 min ladder the login uses, which caps a
# source at ~17 tries an hour per ledger, about 50 across the three
# (header and sockets, query, cross-site query) — nothing against 64 bits.
DEVICE_TOKEN_FREE_ATTEMPTS = 5
# Outbound-fetch tier (add-by-url without an admin session): per-source
# request budget within the window.
URL_FETCH_WINDOW_SEC = 60.0
URL_FETCH_MAX_PER_WINDOW = 10

# Trusted immediate peers whose ``X-Forwarded-For`` we honor for the
# throttle identity. Only LOOPBACK by default: the web process runs on the
# same box as the core and forwards every dashboard caller's real address,
# so trusting it gives each dashboard user their own throttle bucket
# instead of lumping them all under 127.0.0.1. A client-supplied XFF from
# any other peer is ignored and throttling keys on the real transport peer,
# so a LAN host can't mint unlimited fresh zero-failure buckets by rotating
# the header. An operator fronting the core with a real proxy adds that
# proxy's LAN address here.
#
# On a WSL host the loopback entries don't count (:func:`proxy_trusted`):
# every program on the Windows PC arrives from 127.0.0.1 there, so the
# dashboard proves itself with a secret instead (domovoi/web_hop.py).
TRUSTED_PROXIES: set[str] = {"127.0.0.1", "::1"}
LOOPBACK_PEERS = frozenset({"127.0.0.1", "::1"})


def proxy_trusted(peer: str) -> bool:
    """Whether what ``peer`` says it relays for is believed."""
    if peer not in TRUSTED_PROXIES:
        return False
    return not (peer in LOOPBACK_PEERS and host_kind.is_wsl())

# Header a household client presents on the device tier (design: two-tier
# auth, 2026-09-22). Mirrored to ``device_token_path()`` at boot.
DEVICE_TOKEN_HEADER = "X-Device-Token"

# Header the chat agent's generated proxy tools present when they call the
# core back (see :func:`require_chat_callback`). The secret is minted per
# BOOT and embedded in the generated source, so only tool code this
# process generated carries it.
CHAT_CALLBACK_HEADER = "X-Chat-Callback"

# Global login-attempt ceiling — a v1 backstop that caps the endpoint AS A
# WHOLE, independent of the per-source backoff. Even an attacker who rotates
# the per-source key (many real LAN hosts, or a spoofed peer) trips this once
# aggregate failures within the window cross the ceiling; every login then
# 429s until the window drains. Sized well above any believable fat-finger
# rate so honest users never hit it.
GLOBAL_LOGIN_WINDOW_SEC = 300.0
# A source with no failure for this long is forgotten (its streak and its
# wait start over), so the ledger doesn't grow with every address that
# ever failed (security review R7F-ROUTES-2). Far past any wait it could
# still owe (BACKOFF_CAP_SEC). Swept at most once a LOGIN_SWEEP_SEC.
LOGIN_FORGET_AFTER_SEC = 3600.0
LOGIN_SWEEP_SEC = 60.0
GLOBAL_LOGIN_MAX_FAILURES = 50
# Security review round 7 (R7-ROUTE-12): once the ceiling trips it holds
# back only the networks that failed inside the window (an IPv6 /64, an
# IPv4 address), so one LAN host cycling addresses can no longer lock the
# admin out of signing in. Networks with no failure in the window share
# this small reserve while the ceiling is tripped, one slot each. A request
# that presents the household token or a live admin cookie (a paired
# browser) is held by its own ladder and by the paired callers' own,
# higher ceiling, which unpaired failures never fill.
GLOBAL_LOGIN_RESERVE = 10
GLOBAL_LOGIN_PAIRED_MAX_FAILURES = 30

COOKIE_NAME = "domovoi_admin"

# Where the one-time setup code lives. Module-level so tests can point it
# at a tmp dir; production is the server-side config dir.
CONFIG_DIR = Path.home() / ".domovoi"


def setup_code_path() -> Path:
    return CONFIG_DIR / "setup-code.txt"


def device_token_path() -> Path:
    return CONFIG_DIR / "device-token.txt"


def write_private_file(path: Path, content: str) -> Path:
    """Write ``content`` to ``path`` readable by the owner only (0600).

    The file is created with mode 0600 (so it never exists world-readable,
    even for an instant under umask 022) and an existing file is chmod'ed
    to 0600 before it is rewritten, so a file left over from an older
    build is tightened too. On Windows the mode bits only carry the
    read-only flag — best effort; the per-user profile directory is what
    keeps ``~/.domovoi`` private there.

    ``newline="\\n"`` because these files are read by shells as well as by
    Python. Text mode on a Windows host would end the file ``\\r\\n``, and
    while every Python reader here ``.strip()``s that away,
    ``TOKEN=$(cat ~/.domovoi/device-token.txt)`` does not: ``$(...)``
    strips trailing newlines but not the CR, so the token would go into
    ``X-Device-Token`` with a stray carriage return and simply never
    match."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if path.exists():
            os.chmod(path, 0o600)
    except OSError as e:  # pragma: no cover — FS trouble
        log.warning("could not chmod %s: %s", path, e)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
    return path


# ─── Word phrases: the setup code and the household device token ──────────

# 256 short common words → 8 words = 64 bits of entropy. Plain ASCII so
# the code survives any console / copy-paste path (Windows cp1252 hosts).
#
# The bank is FLAT on purpose. Banks split by part of speech (nouns,
# verbs, adjectives, pronouns) read better but are far weaker: each role
# bank would hold a couple of hundred words at best, and grammar then
# constrains which slot takes which word, so a four-word sentence lands
# near 32 bits — a number a patient guesser reaches. Eight words drawn
# uniformly from one 256-word bank is 64 bits and still reads out loud in
# one breath.
_WORDS = (
    "acorn apple arrow autumn badge baker basil beach berry birch bison "
    "blaze bloom bluff brass bread breeze brick brook broom bucket butter "
    "cabin candle canoe carrot cedar chalk cherry chess cider cliff clover "
    "cobble comet coral cotton cradle crane creek cricket crumb crystal "
    "daisy dawn delta denim dove drift drum dusk eagle earth ember fable "
    "falcon feather fern field finch flame flint fog forest fossil fox "
    "frost garden garlic geese ginger glade glass goose grain grape grove "
    "harbor hazel heron hill honey horse iris ivory ivy jade jasper juniper "
    "kettle kite lake lantern larch laurel leaf ledge lemon lilac linen "
    "lotus lunar maple marble meadow mint mirror moss moth mountain mulberry "
    "myrtle napkin nectar nest night north nutmeg oak oasis ocean olive "
    "onyx orchard otter owl paddle pansy paper peach pearl pebble pepper "
    "petal pine planet plum pond poplar poppy prairie quail quartz quill "
    "rain raven reed ridge river robin rocket rose rowan rustic saddle "
    "saffron sage salmon sand satin seed shell shore silver sky slate "
    "smoke snow socket sorrel spark sparrow spice spring spruce squash "
    "stone storm straw stream sugar summer sunset swan sweater table "
    "tallow tansy teapot thistle thorn thyme tiger timber toast topaz "
    "torch trail trout tulip tundra turnip twig umber valley vapor velvet "
    "vine violet wagon walnut water weave wheat willow window winter wolf "
    "wren yarn yarrow zephyr acre alder amber anchor aspen aster bank barn "
    "bay bell boat bone book bough bowl box bud bulb bush cake calf cape "
    "cart cave chime clay coal coast coin cone cork corn cove crow cup "
    "dam dew dock door down draw dune "
).split()
assert len(_WORDS) >= 256, "setup-code wordlist must give >= 8 bits/word"

# Words per phrase. Both the setup code and the household device token use
# eight, so both carry 8 × 8 = 64 bits.
PHRASE_WORDS = 8
DEVICE_TOKEN_WORDS = PHRASE_WORDS


def generate_word_phrase(words: int = PHRASE_WORDS) -> str:
    """``words`` words chosen uniformly from the first 256 of
    :data:`_WORDS`, joined with hyphens. Lowercase ASCII letters and
    hyphens only, so a GENERATED phrase is always canonical and typing it
    back is forgiving — see :func:`normalize_device_token`. A token an
    admin chose is not held to this alphabet
    (:func:`validate_custom_device_token`)."""
    return "-".join(secrets.choice(_WORDS[:256]) for _ in range(words))


def generate_setup_code() -> str:
    return generate_word_phrase()


def write_setup_code(code: str) -> Path:
    """Persist the code owner-readable only; the file's mtime starts the
    :data:`SETUP_CODE_TTL_SEC` window."""
    return write_private_file(setup_code_path(), code + "\n")


def read_setup_code() -> str | None:
    try:
        code = setup_code_path().read_text(encoding="utf-8").strip()
        return code or None
    except OSError:
        return None


def setup_code_age_sec() -> float | None:
    """Seconds since the code file was written, or None when there is no
    file (the window is measured from the file's mtime, which every
    writer here sets by rewriting the file)."""
    try:
        return max(0.0, time.time() - setup_code_path().stat().st_mtime)
    except OSError:
        return None


def setup_code_expired() -> bool:
    """True when a code file exists but is older than
    :data:`SETUP_CODE_TTL_SEC`. A missing file is not "expired" — it is
    absent, which the callers already treat as "no code, no setup"."""
    age = setup_code_age_sec()
    return age is not None and age > SETUP_CODE_TTL_SEC


def delete_setup_code() -> None:
    try:
        setup_code_path().unlink(missing_ok=True)
    except OSError as e:  # pragma: no cover — FS trouble
        log.warning("could not delete setup code file: %s", e)


def verify_setup_code(candidate: str) -> bool:
    """Constant-time compare of the presented code against the file. A
    missing/empty file always fails — no code, no setup — and so does a
    file older than :data:`SETUP_CODE_TTL_SEC` (the next core boot writes
    a fresh one).

    Typing it back is forgiving the way a household token is
    (:func:`normalize_device_token`): a phone's capital first letter,
    spaces or underscores for the dashes, stray spaces around it. That
    canonical compare runs only when the stored code is itself canonical
    (a generated phrase always is), and both compares always run, so the
    timing says nothing about which form matched. The caller's login
    backoff still counts every miss."""
    actual = read_setup_code()
    if actual is None:
        return False
    exact = (candidate or "").strip()
    canonical = normalize_device_token(candidate) or ""
    stored_canonical = actual if normalize_device_token(actual) == actual else None
    exact_ok = secrets.compare_digest(_sha256(exact), _sha256(actual))
    # A non-canonical stored code compares against a digest nothing can
    # produce (the household token's sentinel), never against itself.
    canonical_ok = secrets.compare_digest(
        _sha256(canonical),
        _sha256(stored_canonical) if stored_canonical is not None else _NO_CANONICAL_FORM,
    )
    # Owner rule (2026-11-20): the words may run together at some gaps,
    # but not at all of them. At least one space, dash or underscore
    # must be typed; spaces and dashes may be mixed. So the letters are
    # compared with every separator removed, and only when the typed code
    # holds a separator. That is no easier to guess: the words, and so
    # the letters, are the same eight.
    typed = (candidate or "").strip()
    has_gap = re.search(r"\w[\s_-]+\w", typed) is not None
    joined = re.sub(r"[\s_-]+", "", typed).lower()
    stored_joined = re.sub(r"-", "", stored_canonical) if stored_canonical is not None else None
    joined_ok = secrets.compare_digest(
        _sha256(joined if has_gap else ""),
        _sha256(stored_joined) if stored_joined is not None else _NO_CANONICAL_FORM,
    )
    matched = bool(exact_ok | canonical_ok | joined_ok)
    if setup_code_expired():
        log.info("setup code presented after its %.0f h window", SETUP_CODE_TTL_SEC / 3600)
        return False
    return matched


def stdout_is_terminal() -> bool:
    """True when stdout is an interactive terminal — the only place the
    setup code is printed. Under systemd (or any redirect) stdout is the
    journal or a log file, and whatever lands there ends up in every log
    bundle anyone exports. A missing or closed stdout, or one whose
    ``isatty`` raises, counts as not a terminal."""
    try:
        out = sys.stdout
        return out is not None and bool(out.isatty())
    except Exception:
        return False


def setup_code_whereabouts() -> str:
    """Where an admin finds the setup code, WITHOUT the code: safe for the
    log. Plain ASCII, like the banner (Windows cp1252 consoles)."""
    return (
        f"the setup code is in {setup_code_path()} on the Domovoi server "
        "(readable by the user the core runs as); open the dashboard, "
        'Settings > Advanced > Admin > "set up admin", and enter it there'
    )


def _print_setup_qr(code: str) -> None:
    """Under a banner that already shows ``code`` on a terminal: the same
    code as a QR a phone opens the dashboard with (:mod:`domovoi.setup_qr`,
    the code in the URL fragment only). Best effort: a failure here never
    stops the boot, and says nothing about the code."""
    try:
        from domovoi import setup_qr

        block = setup_qr.terminal_block(code)
        if block:
            print(block, flush=True)
    except Exception as e:  # pragma: no cover — never fatal
        log.info("setup-code QR not shown: %s", type(e).__name__)


async def ensure_setup_code_if_unclaimed() -> str | None:
    """Core-boot hook (§7.2): when no admin credential exists yet, make
    sure a setup code file exists so the operator can complete first-run
    setup. The code itself is printed only when stdout is a terminal
    (:func:`stdout_is_terminal`); the one log line says where the file is,
    never what is in it. Reuses an existing file's code while it is inside
    its window (a restart must not invalidate the code the operator
    already read); an expired file is replaced. Returns the active code,
    or None when setup is complete."""
    try:
        async with session_scope() as s:
            if await has_admin_auth(s):
                # Claimed — a stale code file must not linger as a
                # phantom credential.
                delete_setup_code()
                return None
    except Exception as e:  # pragma: no cover — DB down at boot
        log.warning("setup-code boot check skipped (DB unreachable): %s", e)
        return None
    code = read_setup_code()
    if code is not None and setup_code_expired():
        log.info("setup code file expired — issuing a fresh code")
        code = None
    if code is None:
        code = generate_setup_code()
        write_setup_code(code)
    if stdout_is_terminal():
        # Someone is watching this terminal: show them the code.
        banner = (
            "\n"
            "============================================================\n"
            " Domovoi first-run setup\n"
            f" Setup code: {code}\n"
            f" (also written to {setup_code_path()})\n"
            " Open the dashboard and enter this code to choose the admin\n"
            " password. The code is deleted once setup completes.\n"
            "============================================================\n"
        )
        print(banner, flush=True)
        _print_setup_qr(code)
    # Never the code: this line reaches the journal either way.
    log.warning("admin setup pending - %s", setup_code_whereabouts())
    return code


# ─── Password hashing (argon2id) ──────────────────────────────────────────


def _hasher():
    from argon2 import PasswordHasher

    return PasswordHasher()  # library defaults = argon2id


#: The ``code`` of a refusal for the admin password typed again into a form
#: (support sessions, the identity backup). It tells that refusal apart from
#: "sign in again first" on the same routes: the dashboard must neither
#: prompt for it nor send the password a second time.
WRONG_PASSWORD_CODE = "admin_password_mismatch"


def hash_password(password: str) -> str:
    return _hasher().hash(password)


def verify_password(password_hash: str, candidate: str) -> bool:
    from argon2.exceptions import VerificationError, VerifyMismatchError

    try:
        return _hasher().verify(password_hash, candidate)
    except (VerifyMismatchError, VerificationError):
        return False
    except Exception as e:  # pragma: no cover — malformed hash
        log.warning("argon2 verify failed unexpectedly: %s", e)
        return False


# ─── admin_auth / admin_sessions primitives ───────────────────────────────


async def has_admin_auth(session: AsyncSession) -> bool:
    row = (
        await session.execute(text("SELECT 1 FROM admin_auth WHERE id = 1"))
    ).first()
    return row is not None


async def get_password_hash(session: AsyncSession) -> str | None:
    row = (
        await session.execute(
            text("SELECT password_hash FROM admin_auth WHERE id = 1")
        )
    ).first()
    return row.password_hash if row else None


async def lock_password_row(session: AsyncSession, *, write: bool = False) -> None:
    """Hold the credential row to the end of the transaction. A password
    reset writes that row first, so it waits for a sign-in or a grant being
    made (shared) and then ends it with the rest; one starting after it
    waits and reads the new password. ``write``: for a password change,
    taken before the old password is read, so one in flight never writes
    over a reset with a password it checked against the old row."""
    mode = "FOR UPDATE" if write else "FOR SHARE"
    await session.execute(text(f"SELECT 1 FROM admin_auth WHERE id = 1 {mode}"))


async def set_password(session: AsyncSession, password: str) -> None:
    """Insert-or-update the single credential row (argon2id hash)."""
    await session.execute(
        text(
            "INSERT INTO admin_auth (id, password_hash) VALUES (1, :h) "
            "ON CONFLICT (id) DO UPDATE SET password_hash = EXCLUDED.password_hash, "
            "updated_at = now()"
        ),
        {"h": hash_password(password)},
    )


def token_sha256(token: str) -> str:
    """The stored form of a bearer token (§7.3: only the sha256 persists).
    Never raises: a JSON frame can carry half a surrogate pair, which plain
    UTF-8 refuses to encode, and an error in a credential check is a path of
    its own. Such a string matches no real token."""
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


_sha256 = token_sha256  # internal alias


# ─── When a session is live: the idle hour and the 90-day cap ─────────────
#
# The model (2026-11-16): a session is ONE password sign-in — one row,
# one Bearer, one browser cookie. Tabs of the browser that signed in share
# it (a reload or a new tab resumes that same row); another browser, another
# device, or a second sign-in in the same browser is another row with its
# own idle clock. So one device's activity never keeps another's session
# alive.
#
# ``last_used_at`` is the session's last ADMIN ACTION (it used to be
# stamped by every use, polls included, which is how a forgotten tab stayed
# admin for weeks). A session that has not acted since it was minted counts
# from ``created_at``; a sign-in stamps both. A session minted before this
# change keeps its old ``last_used_at`` — the last request it made, polls
# included — so a tab that was open across the update stays admin for at
# most one more hour unless someone acts in it, and nobody is signed out
# in the middle of the update itself.

# When the session last acted (or, never having acted, was minted).
_LAST_ACTIVE_SQL = "COALESCE(last_used_at, created_at)"
# When it stops: an hour after that, or at the 90-day cap if sooner, or at
# its hard end (``hard_expires_at``, V074: a session minted from a phone
# grant ends when the grant does; NULL for a password sign-in, and LEAST
# ignores a NULL).
_IDLE_DEADLINE_SQL = (
    f"LEAST({_LAST_ACTIVE_SQL} + make_interval(mins => :idle_min), "
    "created_at + make_interval(days => :max_age_days), hard_expires_at)"
)
# The deadline an admin action RIGHT NOW sets: what ``expires_at`` holds.
_DEADLINE_FROM_NOW_SQL = (
    "LEAST(now() + make_interval(mins => :idle_min), "
    "created_at + make_interval(days => :max_age_days), hard_expires_at)"
)
# A live session by its row's own rules. ``expires_at`` is the idle
# deadline for every session this code wrote; for one from before it is the
# old 30-day expiry, which the last-activity rule bounds. A last-activity
# stamp from the future (the database clock stepped back) beyond the slack
# is refused, never trusted to stretch the hour.
_SESSION_LIVE_SQL = (
    "expires_at > now() "
    "AND (hard_expires_at IS NULL OR hard_expires_at > now()) "
    "AND created_at > now() - make_interval(days => :max_age_days) "
    f"AND {_LAST_ACTIVE_SQL} > now() - make_interval(mins => :idle_min) "
    f"AND {_LAST_ACTIVE_SQL} <= now() + make_interval(secs => :slack_sec)"
)


def _clock_params() -> dict[str, Any]:
    """The bind values every statement above needs, read at call time so a
    test that monkeypatches a tunable gets what it set."""
    return {
        "idle_min": int(SESSION_IDLE_TIMEOUT_MIN),
        "max_age_days": int(SESSION_MAX_AGE_DAYS),
        "slack_sec": float(SESSION_CLOCK_SLACK_SEC),
    }


_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def is_admin_activity(conn: Any) -> bool:
    """Whether a request that passes an admin WRITE gate counts as the
    person acting — the only thing that moves a session's idle clock.

    How the two kinds of request are told apart, and why this way: the
    activity is MARKED BY THE SERVER, never claimed by the client. Only
    the admin write gates (:func:`require_admin_mutation`,
    :func:`require_admin_security`, :func:`domovoi.auth.require_admin`,
    the plugin SDK's ``admin_required`` and the web's own session and
    password routes) ask for it, and only for a request whose HTTP method
    changes something. Everything else that checks a Bearer — the admin
    reads, the device tier's admin fallback, the "is this caller an admin?"
    probes, a WebSocket upgrade, the reload resume — checks it read-only.

    A header the dashboard set on "user-initiated" calls was the other
    choice, and the worse one: every call site would have to remember it,
    a missed one silently stops counting (or a background one silently
    starts), and any script holding the Bearer adds the header to a poll
    and keeps the session alive for ever. Here a script that wants to keep
    a session alive has to keep CHANGING things as admin, which is what an
    admin does, and the 90-day cap ends even that. Every write the
    dashboard sends by itself (device registration, presence, listens, up
    next, printer discovery) is on the device tier and answered by the
    household token before the admin check runs."""
    scope = getattr(conn, "scope", None) or {}
    if scope.get("type") != "http":
        return False   # a WebSocket upgrade is never the person acting
    return str(scope.get("method") or "").upper() not in _SAFE_METHODS


# CORE-42 (round 6). The gate runs BEFORE the body is validated and before
# the handler, so stamping there let a write the server refused (a 422 on
# a body of ``{}``, a 404, a 409) restart the hour: a script holding a
# stolen Bearer could keep it alive to the 90-day cap without changing
# anything. Now the gate only NOTES the session (a read-only check) and
# :class:`AdminActivityMiddleware` stamps it once the response is known to
# be a success (2xx). A refused write changes nothing, so it is not an
# admin action. An app without the middleware never stamps: its sessions
# idle out on the hour, which is the safe way to be wrong.
_ACTIVITY_SCOPE_KEY = "domovoi.admin_activity"


def _note_admin_activity(conn: Any, token: str) -> None:
    """Remember that this request passed an admin write gate with
    ``token``; :class:`AdminActivityMiddleware` stamps it on a 2xx."""
    scope = getattr(conn, "scope", None)
    pending = scope.get(_ACTIVITY_SCOPE_KEY) if isinstance(scope, dict) else None
    if isinstance(pending, set):
        pending.add(token)


async def stamp_admin_activity(token: str) -> bool:
    """Restart the idle hour of the live session ``token`` names: the
    stamp an admin action earns. One statement, checked against the same
    live rule, so a session that ended meanwhile is not brought back."""
    async with session_scope() as s:
        row = (
            await s.execute(
                text(
                    "UPDATE admin_sessions SET last_used_at = now(), "
                    f"expires_at = {_DEADLINE_FROM_NOW_SQL} "
                    f"WHERE token_hash = :h AND {_SESSION_LIVE_SQL} RETURNING 1"
                ),
                {"h": _sha256(token), **_clock_params()},
            )
        ).first()
    return row is not None


class AdminActivityMiddleware:
    """Pure ASGI: give each HTTP request a place for the admin write gates
    to note their session, and stamp it only when the response status is
    2xx (CORE-42). Install it INNERMOST on every app that mounts an admin
    write gate (the core and the web process), so the status it sees is
    the router's own answer."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        pending: set[str] = set()
        scope[_ACTIVITY_SCOPE_KEY] = pending
        status: list[int] = []

        async def _send(message: dict) -> None:
            if message.get("type") == "http.response.start":
                status.append(int(message.get("status") or 0))
            await send(message)

        try:
            await self.app(scope, receive, _send)
        finally:
            if pending and status and 200 <= status[0] < 300:
                for token in pending:
                    try:
                        await stamp_admin_activity(token)
                    except Exception as e:  # the answer is already sent
                        log.warning("admin activity stamp failed: %s", e)


async def prune_dead_sessions(session: AsyncSession) -> int:
    """Delete sessions that have been over (idle, expired or past the cap)
    for :data:`SESSION_PRUNE_AFTER_DAYS`. Run at each sign-in, so the table
    holds the live sessions and the recently ended ones and nothing else.
    Phone grants past their end go at the same time (with any session they
    minted, which ended with them: ``hard_expires_at``)."""
    await session.execute(text("DELETE FROM admin_phone_grants WHERE expires_at <= now()"))
    result = await session.execute(
        text(
            "DELETE FROM admin_sessions WHERE "
            f"LEAST(expires_at, {_IDLE_DEADLINE_SQL}) "
            "< now() - make_interval(days => :prune_days) RETURNING 1"
        ),
        {**_clock_params(), "prune_days": int(SESSION_PRUNE_AFTER_DAYS)},
    )
    return len(result.all())


async def create_session(
    session: AsyncSession,
    label: str | None = None,
    *,
    phone_grant_id: int | None = None,
    hard_expires_at: datetime | None = None,
    device_id: str | None = None,
) -> str:
    """Mint a 256-bit bearer token; store only its sha256. Returns the
    raw token — the ONLY time it exists outside the caller's memory.

    ``device_id``: the phone or browser it was signed in on (V090). A change
    of whose that device is revokes every session bound to it
    (:func:`revoke_device_sessions`).

    Called once the password (login) or the setup code plus a new
    password (first-run setup) has been proved, so the row is stamped
    ``signed_in_at = now()`` and ``last_used_at = now()``: signing in is
    the first admin action, and the idle hour counts from it.

    With ``phone_grant_id`` the session was minted from a phone grant
    (:func:`exchange_phone_grant`), not the password: ``signed_in_at``
    stays NULL, so it is never "freshly signed in" and can never mint a
    grant of its own (:func:`signed_in_recently`). ``hard_expires_at``
    is the grant's own end: the session is refused after it whatever its
    idle hour says."""
    await prune_dead_sessions(session)
    token = secrets.token_hex(32)  # 256 bits
    signed_in = "NULL" if phone_grant_id is not None else "now()"
    bound = await sessions_have_device(session)
    await session.execute(
        text(
            "INSERT INTO admin_sessions "
            "(token_hash, label, expires_at, signed_in_at, last_used_at, "
            "phone_grant_id, hard_expires_at" + (", device_id" if bound else "") + ") "
            "VALUES (:h, :label, LEAST(now() + make_interval(mins => :idle_min), "
            "CAST(:hard AS timestamptz)), "
            f"{signed_in}, now(), :grant, :hard" + (", :dev" if bound else "") + ")"
        ),
        {
            "h": _sha256(token),
            "label": label,
            "idle_min": int(SESSION_IDLE_TIMEOUT_MIN),
            "grant": phone_grant_id,
            "hard": hard_expires_at,
            "dev": device_id,
        },
    )
    return token


_SESSIONS_HAVE_DEVICE = False


async def sessions_have_device(session: AsyncSession) -> bool:
    """Whether V090's ``admin_sessions.device_id`` is there (cached once
    it is)."""
    global _SESSIONS_HAVE_DEVICE
    if not _SESSIONS_HAVE_DEVICE:
        row = (await session.execute(text(
            "SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() "
            "AND table_name = 'admin_sessions' AND column_name = 'device_id'"
        ))).first()
        _SESSIONS_HAVE_DEVICE = row is not None
    return _SESSIONS_HAVE_DEVICE


async def end_admin_on_person_devices(session: AsyncSession, person_id: int) -> list[str]:
    """A person is being deleted: their phones and browsers stop being
    theirs (the FK's ON DELETE SET NULL), which is an owner change like any
    other (owner decision 2026-11-30). So, before the delete: every such
    device's phone admin grant and bound admin sessions end, and its claim
    key goes (it would act as nobody). Returns the device ids, for the
    caller's ``device_owner_changed`` events."""
    try:
        async with session.begin_nested():
            ids = [str(r[0]) for r in (await session.execute(
                text("SELECT device_id FROM devices WHERE owner_person_id = :p"), {"p": person_id},
            )).all()]
            if not ids:
                return []
            await session.execute(
                text("DELETE FROM admin_phone_grants WHERE device_id = ANY(:ids)"), {"ids": ids},
            )
            for d in ids:
                await revoke_device_sessions(session, d)
            await session.execute(
                text("UPDATE devices SET claim_key_hash = NULL, owner_claimed_at = NULL "
                     "WHERE owner_person_id = :p"),
                {"p": person_id},
            )
            from domovoi import chat_access

            if await chat_access.has_follow_columns(session):
                await session.execute(
                    text("UPDATE devices SET chats_person_id = NULL WHERE chats_person_id = :p"),
                    {"p": person_id},
                )
            return ids
    except Exception as e:  # noqa: BLE001 — a database before V051/V074
        log.info("person %s: devices' admin not ended (%s)", person_id, type(e).__name__)
        return []


async def revoke_device_sessions(session: AsyncSession, device_id: str) -> int:
    """End every admin session signed in on ``device_id`` (V090): a change
    of whose that device is ends admin on it (owner decision 2026-11-30)."""
    if not device_id or not await sessions_have_device(session):
        return 0
    rows = (await session.execute(
        text("DELETE FROM admin_sessions WHERE device_id = :d RETURNING 1"), {"d": device_id},
    )).all()
    return len(rows)


async def validate_token(
    session: AsyncSession, token: str | None, *, activity: bool = False
) -> bool:
    """True iff the token maps to a live session: inside its idle hour and
    its 90-day cap.

    ``activity=True`` (an admin action: see :func:`is_admin_activity`)
    also stamps ``last_used_at = now()`` and moves ``expires_at`` to an
    hour from now — never past ``created_at + SESSION_MAX_AGE_DAYS``. One
    statement, so nothing can end the session between the check and the
    stamp. Without it this is a pure read: a poll, a socket or a page load
    holding the Bearer writes nothing and moves nothing."""
    if not token:
        return False
    params = {"h": _sha256(token), **_clock_params()}
    if activity:
        stmt = (
            "UPDATE admin_sessions SET last_used_at = now(), "
            f"expires_at = {_DEADLINE_FROM_NOW_SQL} "
            f"WHERE token_hash = :h AND {_SESSION_LIVE_SQL} RETURNING 1"
        )
    else:
        stmt = f"SELECT 1 FROM admin_sessions WHERE token_hash = :h AND {_SESSION_LIVE_SQL}"
    row = (await session.execute(text(stmt), params)).first()
    return row is not None


@dataclass(frozen=True)
class IdleClock:
    """When a live session idles out, by the DATABASE's clock, and how
    many whole seconds of it are left (rounded up, so at least 1 while it
    is live). A browser counts from ``remaining_sec`` on its own clock,
    never from ``until`` — the same rule as :class:`ResumeWindow`."""

    until: datetime
    remaining_sec: int

    def as_json(self) -> dict[str, Any]:
        return {"idle_until": self.until.isoformat(), "idle_in_sec": self.remaining_sec}


async def session_idle_clock(
    session: AsyncSession, *, token: str | None = None, cookie: str | None = None
) -> IdleClock | None:
    """Read-only: the idle clock of the live session ``token`` (the
    Bearer) or else ``cookie`` (the browser cookie) names; None when it
    names no live session. Moves nothing — the status probe calls it."""
    if token:
        where, value = "token_hash = :k", _sha256(token)
    elif cookie:
        where, value = "cookie_hash = :k", _sha256(cookie)
    else:
        return None
    row = (
        await session.execute(
            text(
                f"SELECT {_IDLE_DEADLINE_SQL} AS until, "
                f"ceil(EXTRACT(EPOCH FROM ({_IDLE_DEADLINE_SQL} - now())))::int AS remaining "
                f"FROM admin_sessions WHERE {where} AND {_SESSION_LIVE_SQL}"
            ),
            {"k": value, **_clock_params()},
        )
    ).first()
    if row is None:
        return None
    return IdleClock(until=row.until, remaining_sec=max(1, int(row.remaining)))


SessionEnd = Literal["idle", "ended"]


async def session_end_reason(session: AsyncSession, token: str | None) -> SessionEnd | None:
    """Why the session ``token`` names is over, for the page that held it:
    ``"idle"`` when it ran out its hour without an admin action (inside
    its 90-day cap), ``"ended"`` for anything else (signed out, revoked,
    a password change elsewhere, the cap, or a row long since pruned).
    None while it is live. Read-only."""
    if not token:
        return None
    if await validate_token(session, token):
        return None
    row = (
        await session.execute(
            text(
                "SELECT 1 FROM admin_sessions WHERE token_hash = :h "
                "AND created_at > now() - make_interval(days => :max_age_days) "
                f"AND {_LAST_ACTIVE_SQL} <= now() - make_interval(mins => :idle_min)"
            ),
            {"h": _sha256(token), **_clock_params()},
        )
    ).first()
    return "idle" if row is not None else "ended"


async def revoke_session(session: AsyncSession, token_hash: str) -> bool:
    row = (
        await session.execute(
            text("DELETE FROM admin_sessions WHERE token_hash = :h RETURNING 1"),
            {"h": token_hash},
        )
    ).first()
    return row is not None


# ─── The browser's session cookie: its own secret, never the Bearer ───────
#
# Review finding 4 (2026-10-14). The cookie used to carry the Bearer itself,
# and a browser sends a cookie to every PORT of its host: each other service
# on the Domovoi server (a plugin's container, a room's MPD stream, anything
# else the household runs there) received a 90-day admin token with every
# request the browser made to it. Now login and setup give the browser a
# cookie of its own — 256 random bits — and the session row keeps only its
# sha256 (``cookie_hash``, V028) beside the Bearer WRAPPED under it
# (``cookie_token``: the token XORed with HMAC-SHA256(cookie, a label), so
# the database alone never yields the Bearer, and the cookie yields it only
# through ``POST /api/auth/resume``, inside the reload window).
#
# What the cookie does: render authenticated GET state (the read tier, as
# before) and, inside the reload window, resume. What it never is: a
# Bearer. A session created before V028 has no ``cookie_hash``, so its old
# cookie — the raw Bearer — stops rendering anything after the upgrade: the
# browser reads as signed out until its owner signs in once more (a tab
# that still holds the Bearer in memory keeps working).

_COOKIE_WRAP_LABEL = b"domovoi admin session cookie: wraps the session token"


def _cookie_pad(cookie: str) -> bytes:
    return hmac.new(cookie.encode(), _COOKIE_WRAP_LABEL, hashlib.sha256).digest()


def _xor_hex(value_hex: str | None, cookie: str) -> str | None:
    """``value`` (64 hex: 32 bytes) XOR the cookie's pad, as hex, or None
    for anything that is not 32 bytes of hex."""
    if not value_hex:
        return None
    try:
        raw = bytes.fromhex(value_hex)
    except ValueError:
        return None
    pad = _cookie_pad(cookie)
    if len(raw) != len(pad):
        return None
    return bytes(a ^ b for a, b in zip(raw, pad)).hex()


def wrap_token(token: str, cookie: str) -> str | None:
    """The Bearer, wrapped under the cookie (hex). None for a token that is
    not the 64-hex form :func:`create_session` mints."""
    return _xor_hex(token, cookie)


def unwrap_token(wrapped: str | None, cookie: str) -> str | None:
    """:func:`wrap_token` undone: the Bearer, given the right cookie."""
    return _xor_hex(wrapped, cookie)


async def issue_session_cookie(session: AsyncSession, token: str) -> str:
    """Give the session ``token`` names a browser cookie of its own and
    return it: a fresh 256-bit secret, stored as its sha256 beside the
    Bearer wrapped under it. Called by login and setup right after
    :func:`create_session`; the value goes into the ``Set-Cookie`` and
    nowhere else."""
    cookie = secrets.token_urlsafe(32)  # 256 bits
    await session.execute(
        text(
            "UPDATE admin_sessions SET cookie_hash = :ch, cookie_token = :ct "
            "WHERE token_hash = :h"
        ),
        {"ch": _sha256(cookie), "ct": wrap_token(token, cookie), "h": _sha256(token)},
    )
    return cookie


# The resume key (V092, security review R7F-ROUTES-1). The cookie reaches
# every port of this host, and the resume's same-origin check reads only
# headers a non-browser client sets at will, so the cookie alone must never
# be enough to take the Bearer back. Login and setup also mint this second
# secret: it goes out in the sign-in ANSWER only, the dashboard keeps it in
# its own page storage (scoped by the browser to this exact origin, port
# included), and the row keeps only its sha256. :func:`resume_session`
# needs both. A session with no key (one from before V092, a phone grant's,
# a script's that never asked) never resumes.

RESUME_KEY_HEADER = "X-Domovoi-Resume-Key"

_SESSIONS_HAVE_RESUME_KEY = False


async def sessions_have_resume_key(session: AsyncSession) -> bool:
    """Whether V092's ``admin_sessions.resume_key_hash`` is there (cached
    once it is)."""
    global _SESSIONS_HAVE_RESUME_KEY
    if not _SESSIONS_HAVE_RESUME_KEY:
        row = (await session.execute(text(
            "SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() "
            "AND table_name = 'admin_sessions' AND column_name = 'resume_key_hash'"
        ))).first()
        _SESSIONS_HAVE_RESUME_KEY = row is not None
    return _SESSIONS_HAVE_RESUME_KEY


async def issue_resume_key(session: AsyncSession, token: str) -> str | None:
    """Give the session ``token`` names a resume key and return it (a fresh
    256-bit secret; the row keeps its sha256). None on a database before
    V092: that session simply never resumes. Called by login and setup
    right after :func:`issue_session_cookie`; the value goes into the
    sign-in answer and nowhere else."""
    if not await sessions_have_resume_key(session):
        return None
    key = secrets.token_urlsafe(32)  # 256 bits
    await session.execute(
        text("UPDATE admin_sessions SET resume_key_hash = :rk WHERE token_hash = :h"),
        {"rk": _sha256(key), "h": _sha256(token)},
    )
    return key


async def validate_cookie(session: AsyncSession, cookie: str | None) -> bool:
    """:func:`validate_token` for the browser cookie: True iff it names a
    live session. Read-only: the cookie authorizes no change, so nothing it
    does is an admin action, and a page load (or a script reloading one)
    never keeps a session alive. A pre-V028 cookie (the raw Bearer)
    matches nothing."""
    if not cookie:
        return False
    row = (
        await session.execute(
            text(f"SELECT 1 FROM admin_sessions WHERE cookie_hash = :ch AND {_SESSION_LIVE_SQL}"),
            {"ch": _sha256(cookie), **_clock_params()},
        )
    ).first()
    return row is not None


async def cookie_session_hash(session: AsyncSession, cookie: str | None) -> str | None:
    """Read-only: the ``token_hash`` of the session the cookie names (the
    session list marks it "current"), or None."""
    if not cookie:
        return None
    row = (
        await session.execute(
            text("SELECT token_hash FROM admin_sessions WHERE cookie_hash = :ch"),
            {"ch": _sha256(cookie)},
        )
    ).first()
    return row.token_hash if row else None


# ─── Resuming the sign-in after a reload ─────────────────────────────────
#
# Owner decision 2026-10-14: "Refreshing should not lose admin on the same
# machine, same session." Revised 2026-11-16 with the idle timeout: the
# window counts from the session's last ADMIN ACTION, not from the sign-in.
# A reload inside the idle hour keeps admin — the "Domovoi has been updated,
# reload" toast right after pressing Update included — and after it the
# person signs in again, the same rule as an open tab.
#
# The dashboard holds its Bearer in JS memory only, so a reload forgets it;
# the HttpOnly ``SameSite=Strict`` cookie the sign-in set survives. While
# the session is live and acted less than ``window`` minutes ago (the
# setting, never more than the idle hour), the web process unwraps the
# session's Bearer with the cookie and hands it back to the page holding the
# cookie (``POST /api/auth/resume``, which adds the same-origin and
# ``X-Requested-With`` rules).
#
# A resume is NOT an admin action and moves nothing: a page that reloads
# itself on a timer (a kiosk, an auto-refresh extension) must not keep a
# session alive. Nothing new is minted either. The resumed page holds
# exactly the session the sign-in made, so signing out from any tab,
# revoking it, a password change from another session and
# ``--reset-admin`` (which all delete the row) end the resume too, and
# another browser — which has its own cookie, or none — never inherits it.
# A session minted before V028 has no cookie of its own and never resumes.

# The longest window an admin may choose (Settings → Advanced): the idle
# hour. A reload window longer than the session it resumes would be a
# setting that says something the server does not do. One number, in
# domovoi/config.py.
RELOAD_WINDOW_MAX_MIN = ADMIN_RELOAD_WINDOW_MAX_MIN


@dataclass(frozen=True)
class ResumeWindow:
    """When a session's reload window ends, by the DATABASE's clock (the
    one its last action was stamped with), and how many seconds of it are
    left (rounded up, so at least 1 while it is open). A browser counts
    from ``remaining_sec`` on its own clock, never from ``until``: a phone
    whose clock is off would otherwise say "signed in until" a time that
    is not."""

    until: datetime
    remaining_sec: int

    def as_json(self) -> dict[str, Any]:
        return {
            "resume_until": self.until.isoformat(),
            "resume_in_sec": self.remaining_sec,
        }


def clamp_reload_window(value: Any) -> int:
    """A window in whole minutes, 0..:data:`RELOAD_WINDOW_MAX_MIN`, from
    whatever the setting holds, and never more than the idle hour
    (:data:`SESSION_IDLE_TIMEOUT_MIN`). Anything that is not a whole
    number — ``True`` included, which Python counts as one — is 0: closed,
    the behaviour before the setting existed."""
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, min(RELOAD_WINDOW_MAX_MIN, int(SESSION_IDLE_TIMEOUT_MIN), value))


# The deadline is the end of the window or the session's 90-day absolute
# cap, whichever comes first: a window never outlives the session. Where
# _RESUME_LIVE_SQL holds, both are after now(), so the seconds left (rounded
# up) are at least 1.
_RESUME_DEADLINE_SQL = (
    f"LEAST({_LAST_ACTIVE_SQL} + make_interval(mins => :w), "
    "created_at + make_interval(days => :max_age_days), hard_expires_at)"
)
# The session is live (its idle hour, its cap, and no last-activity stamp
# from the future past the slack — review finding 3's rule, now on the
# stamp the window counts from) and acted less than `w` minutes ago.
_RESUME_LIVE_SQL = (
    f"cookie_hash = :ch AND {_SESSION_LIVE_SQL} "
    f"AND {_LAST_ACTIVE_SQL} > now() - make_interval(mins => :w)"
)


async def resume_deadline(
    session: AsyncSession, cookie: str | None, window_min: int
) -> ResumeWindow | None:
    """Read-only: the reload window of the live session the browser
    ``cookie`` names, or None when it has none (no cookie, an unknown /
    idle / expired / revoked session, a session from before V028, a window
    of 0, or a window that has closed). Moves nothing — the status probe
    calls it on every page load."""
    window = clamp_reload_window(window_min)
    if not cookie or window <= 0 or not await sessions_have_resume_key(session):
        return None
    row = (
        await session.execute(
            text(
                f"SELECT {_RESUME_DEADLINE_SQL} AS until, "
                f"ceil(EXTRACT(EPOCH FROM ({_RESUME_DEADLINE_SQL} - now())))::int "
                "AS remaining "
                f"FROM admin_sessions WHERE {_RESUME_LIVE_SQL} "
                # A session with no resume key (before V092) never resumes,
                # so the probe never says it can.
                "AND resume_key_hash IS NOT NULL"
            ),
            {"ch": _sha256(cookie), "w": window, **_clock_params()},
        )
    ).first()
    if row is None:
        return None
    return ResumeWindow(until=row.until, remaining_sec=max(1, int(row.remaining)))


async def resume_session(
    session: AsyncSession, cookie: str | None, window_min: int,
    resume_key: str | None = None,
) -> tuple[str, ResumeWindow] | None:
    """The resume itself: find the live session the browser ``cookie``
    names, inside its reload window, check the page's ``resume_key``
    against the one the sign-in minted for THAT session (V092,
    R7F-ROUTES-1: the cookie reaches every port of the host, the key only
    this origin's page storage), and unwrap its Bearer with the cookie.
    Returns ``(token, window)``, or None when the session is not resumable
    for any reason: no key, a wrong key, a key of another session, a
    session that has none. The unwrapped token must hash to the row's own
    ``token_hash``, or nothing is returned.

    Read-only, on purpose: a resume is not an admin action (see the
    section comment), so the idle clock does not move. A session ended
    between this read and the page's next request simply answers that
    request 401, as it would have a moment later anyway."""
    window = clamp_reload_window(window_min)
    if not cookie or not resume_key or window <= 0:
        return None
    if not await sessions_have_resume_key(session):
        return None
    row = (
        await session.execute(
            text(
                f"SELECT token_hash, cookie_token, resume_key_hash, "
                f"{_RESUME_DEADLINE_SQL} AS until, "
                f"ceil(EXTRACT(EPOCH FROM ({_RESUME_DEADLINE_SQL} - now())))::int "
                "AS remaining "
                f"FROM admin_sessions WHERE {_RESUME_LIVE_SQL}"
            ),
            {"ch": _sha256(cookie), "w": window, **_clock_params()},
        )
    ).first()
    if row is None:
        return None
    if not row.resume_key_hash or not hmac.compare_digest(
        _sha256(resume_key), row.resume_key_hash
    ):
        log.info("a session cookie matched, but without its own resume key; not resumed")
        return None
    token = unwrap_token(row.cookie_token, cookie)
    if token is None or not hmac.compare_digest(_sha256(token), row.token_hash):
        log.warning("a session cookie matched, but the token it wraps did not; not resumed")
        return None
    return token, ResumeWindow(until=row.until, remaining_sec=max(1, int(row.remaining)))


async def mark_signed_in(session: AsyncSession, token_hash: str | None) -> None:
    """A session has just proved the password again (a password change
    re-verifies the old one): stamp it, and restart its idle hour — that
    was an admin action too."""
    if not token_hash:
        return
    await session.execute(
        text(
            "UPDATE admin_sessions SET signed_in_at = now(), last_used_at = now(), "
            f"expires_at = {_DEADLINE_FROM_NOW_SQL} WHERE token_hash = :h"
        ),
        {"h": token_hash, **_clock_params()},
    )


async def revoke_other_sessions(session: AsyncSession, keep_token_hash: str | None) -> int:
    """Delete every session except ``keep_token_hash`` (the caller's own).
    Used on password change: a token minted under the old password must
    not survive it. Returns how many were revoked."""
    if keep_token_hash is None:
        result = await session.execute(text("DELETE FROM admin_sessions RETURNING 1"))
    else:
        result = await session.execute(
            text("DELETE FROM admin_sessions WHERE token_hash <> :keep RETURNING 1"),
            {"keep": keep_token_hash},
        )
    return len(result.all())


# ─── Household device token (the device tier) ─────────────────────────────

# Anything that separates words when a person types the phrase back:
# spaces (including the ones a phone keyboard inserts), underscores, and
# runs of hyphens. All of them collapse to ONE hyphen.
_DEVICE_TOKEN_SEPARATORS = re.compile(r"[\s_\-]+")


def normalize_device_token(value: str | None) -> str | None:
    """The CANONICAL form of a household token: trimmed, lowercased, every
    run of whitespace / underscores / hyphens collapsed to a single hyphen,
    no leading or trailing hyphen. ``None`` when nothing is left.

    This is the forgiving-typing helper, NOT the storage rule. A token is
    stored exactly as it was chosen (see
    :func:`validate_custom_device_token`); this canonical form is the
    SECOND thing a presented candidate is compared against, and only when
    the stored token is itself canonical — which a generated phrase and an
    old 64-hex token both are. So ``acorn maple …``, ``Acorn-Maple-…`` and
    ``acorn_maple_…`` still pair as one token and the person who reads the
    phrase off the dashboard into a phone is not punished for how their
    keyboard felt, while ``MyT0ken!!`` keeps every bit of its capitals.

    Where the alphabet used to come from, and why it does not any more:
    lowercase-and-hyphens was the intersection of the transports the token
    travels on, and the binding one was the
    ``domovoi.device-token.<token>`` WebSocket **subprotocol**, which RFC
    6455 requires to be an RFC 9110 *token* — no spaces, at all, ever. That
    grammar belonged to the transport, not to the token, and it is now
    fixed where it lives: the browser offers
    ``domovoi.device-token-b64.<base64url(token)>`` instead
    (``web/static/data.js`` + ``web/backend/main.py``), whose alphabet is a
    legal token for any value. A chosen token may therefore hold any
    printable ASCII, spaces and punctuation included.

    On the CANDIDATE side this deliberately treats anything Python's ``\\s``
    matches as a separator, which includes NEL (U+0085) and NBSP (U+00A0) —
    the characters a phone keyboard inserts. Do not "tighten" it to
    ``[ \\t_-]``: the printable-ASCII rule applies at SET time
    (:func:`validate_custom_device_token`), not to what someone types back.

    Old 64-hex tokens (``secrets.token_hex(32)``, what every install minted
    before the phrase existed) are already lowercase with no separators, so
    normalising one returns it unchanged and it keeps validating by both
    paths — see :func:`validate_device_token`.
    """
    if value is None:
        return None
    cleaned = _DEVICE_TOKEN_SEPARATORS.sub("-", value.strip().lower()).strip("-")
    return cleaned or None


# ─── The rule for an admin-CHOSEN household token ─────────────────────────

# Floor and cap on the STORED form (after the outer whitespace is trimmed).
# The floor is the only strength rule there is — the owner's call, stated in
# the dialog: a token a person picked is easier to remember and easier to
# guess, and :data:`DEVICE_TOKEN_BACKOFF` is all that stands behind it. The
# cap is not a limit anybody meets; it exists so nothing downstream (the
# base64url subprotocol, the mirror file, a header buffer) has to guess.
DEVICE_TOKEN_MIN_LEN = 12
DEVICE_TOKEN_MAX_LEN = 128


class DeviceTokenRejected(ValueError):
    """A proposed household token the SET endpoints will not store.

    The message is written for the person standing at the dialog and is
    handed to them verbatim as a 400 detail. It NEVER quotes the offending
    value: a rejected token is still a near-miss secret, and this error
    travels back over the wire and into whatever the client logs."""


def validate_custom_device_token(value: str | None) -> str:
    """Return the form to STORE for an admin-chosen household token, or
    raise :class:`DeviceTokenRejected`.

    One function, called by both SET endpoints (core and web), because the
    rule existing twice is the rule drifting.

    The rule:

    * **trim the outer whitespace and change nothing else.** Trimming is
      not cosmetic — ``read_device_token_file`` and every harness read the
      mirror file back with ``.strip()``, and OkHttp trims a header value,
      so a stored token with edge whitespace could never be presented back
      and :func:`ensure_device_token` would rewrite the mirror on every
      boot. Interior spaces are fine and are kept.
    * **printable ASCII only**, 0x20 (space) through 0x7E (``~``). Control
      characters are refused because a header value may not carry them and
      ``.strip()`` would eat them at the edges anyway. Non-ASCII is refused
      because it fails SILENTLY rather than loudly: Starlette decodes
      header bytes as latin-1, so a UTF-8 token arrives mojibake'd and
      simply never compares equal, while the web→core proxy hop (httpx)
      raises ``UnicodeEncodeError`` and turns a 401 into a 500. No emoji,
      which is also where the owner drew the line.
    * **at least :data:`DEVICE_TOKEN_MIN_LEN` characters**, measured on the
      trimmed form; at most :data:`DEVICE_TOKEN_MAX_LEN`.
    * **something other than separators.** ``- - - - - - -`` passes every
      rule above and normalises to ``None``; storing it would leave the
      household matchable only by the exact string and buys nothing.
    """
    if value is None or not isinstance(value, str):
        raise DeviceTokenRejected("a token is required")
    token = value.strip()
    for ch in token:
        code = ord(ch)
        if code > 0x7F:
            raise DeviceTokenRejected(
                "letters, digits, punctuation and spaces only — no emoji or "
                "other non-ASCII characters"
            )
        if code < 0x20 or code == 0x7F:
            raise DeviceTokenRejected(
                "letters, digits, punctuation and spaces only — no control "
                "characters, tabs or line breaks"
            )
    if len(token) < DEVICE_TOKEN_MIN_LEN:
        raise DeviceTokenRejected(
            f"at least {DEVICE_TOKEN_MIN_LEN} characters"
        )
    if len(token) > DEVICE_TOKEN_MAX_LEN:
        raise DeviceTokenRejected(
            f"at most {DEVICE_TOKEN_MAX_LEN} characters"
        )
    if normalize_device_token(token) is None:
        raise DeviceTokenRejected(
            "use something other than spaces, hyphens and underscores"
        )
    return token


def generate_device_token() -> str:
    """A household token a person can read out loud: eight words from the
    same 256-word bank the setup code uses, hyphen-joined. 64 bits, the
    same strength as the setup code, and short enough to say down a
    hallway. Guessing it is what :data:`DEVICE_TOKEN_BACKOFF` prices."""
    return generate_word_phrase(DEVICE_TOKEN_WORDS)


async def get_device_token(session: AsyncSession) -> str | None:
    row = (
        await session.execute(
            text("SELECT token FROM household_device_tokens WHERE id = 1")
        )
    ).first()
    return row.token if row else None


async def _mint_device_token(session: AsyncSession, *, replace: bool) -> str:
    token = generate_device_token()  # 8 words, 64 bits, already canonical
    if replace:
        await session.execute(
            text(
                "INSERT INTO household_device_tokens (id, token, token_hash) "
                "VALUES (1, :t, :h) "
                "ON CONFLICT (id) DO UPDATE SET token = EXCLUDED.token, "
                "token_hash = EXCLUDED.token_hash, rotated_at = now()"
            ),
            {"t": token, "h": _sha256(token)},
        )
        return token
    # Two processes boot at once (core + web on one box): whichever INSERT
    # lands first wins and the other reads it back — never two tokens.
    await session.execute(
        text(
            "INSERT INTO household_device_tokens (id, token, token_hash) "
            "VALUES (1, :t, :h) ON CONFLICT (id) DO NOTHING"
        ),
        {"t": token, "h": _sha256(token)},
    )
    current = await get_device_token(session)
    return current if current is not None else token


async def ensure_device_token_row(session: AsyncSession) -> str:
    """Return the household token, minting the single row if absent."""
    token = await get_device_token(session)
    if token is not None:
        return token
    return await _mint_device_token(session, replace=False)


async def rotate_device_token(session: AsyncSession) -> str:
    """Replace the household token in place with a freshly GENERATED
    phrase. The previous token is refused from this moment; the file mirror
    is rewritten by the caller (:func:`write_device_token_file`)."""
    return await _mint_device_token(session, replace=True)


async def set_device_token(session: AsyncSession, value: str | None) -> str:
    """Replace the household token in place with one an admin CHOSE.

    Validates through :func:`validate_custom_device_token` (which raises
    :class:`DeviceTokenRejected` the endpoints turn into a 400) and then
    does exactly what :func:`rotate_device_token` does: one row, new
    ``token_hash``, ``rotated_at = now()``. Setting a token IS a rotation —
    every other device in the household has to be given the new one — and
    the caller rewrites the mirror file the same way."""
    token = validate_custom_device_token(value)
    await session.execute(
        text(
            "INSERT INTO household_device_tokens (id, token, token_hash) "
            "VALUES (1, :t, :h) "
            "ON CONFLICT (id) DO UPDATE SET token = EXCLUDED.token, "
            "token_hash = EXCLUDED.token_hash, rotated_at = now()"
        ),
        {"t": token, "h": _sha256(token)},
    )
    return token


# A hash no candidate can reach: the compare against it is real work that
# can never succeed. It exists so the canonical branch below runs the SAME
# two operations whether or not the stored token happens to be canonical —
# a skipped compare is a 1.8 µs timing oracle that separates "still on the
# generated phrase" from "a chosen token with capitals or punctuation",
# which is exactly the bit that tells a guesser whether to run a wordlist.
_NO_CANONICAL_FORM = _sha256("\x00no-canonical-form\x00" + secrets.token_hex(32))

# `stored == normalize(stored)` is secret-dependent work, so it is done
# ONCE per stored token rather than on every compare: (token_hash, the hash
# the canonical branch compares against). One row per install means one
# entry; a rotation changes token_hash, which misses the cache and
# recomputes, so there is nothing to invalidate by hand.
_canonical_hash_cache: tuple[str, str] | None = None


def _canonical_token_hash(stored: str | None, stored_hash: str) -> str:
    """The hash a canonicalised candidate is compared against: the stored
    hash when the stored token is itself canonical, and
    :data:`_NO_CANONICAL_FORM` when it is not.

    A sentinel rather than ``None`` so the caller has no branch at all —
    ``x or SENTINEL`` at the compare would still be one secret-dependent
    step, and the whole point is that the compare looks identical either
    way.

    **This guard changes no answer while the write path holds.** Every
    writer stores ``token_hash = sha256(token)``, and
    :func:`normalize_device_token` is idempotent, so the candidate's
    canonical form is always canonical and can never equal a NON-canonical
    stored value: the canonical compare already fails on its own. Measured,
    not assumed — 192 stored x candidate pairs with and without the guard,
    zero differences (``domovoi/tests/test_device_token_phrase.py``
    ``test_the_canonical_guard_changes_no_answer_while_the_row_is_consistent``).
    Do not read that as "delete it". What it guards is the INVARIANT, not
    the arithmetic: the moment a writer stores a hash of anything but the
    verbatim token — hashing the canonical form is exactly what this
    codebase did before the custom-token work — the canonical branch would
    open a chosen token to a respelling of itself, which is the one thing
    the two-form rule promises cannot happen. That case is pinned by
    ``test_a_chosen_token_stays_closed_to_respellings_on_a_mis_hashed_row``."""
    global _canonical_hash_cache
    cached = _canonical_hash_cache
    if cached is not None and cached[0] == stored_hash:
        return cached[1]
    result = _NO_CANONICAL_FORM
    if stored is not None and normalize_device_token(stored) == stored:
        result = stored_hash
    _canonical_hash_cache = (stored_hash, result)
    return result


async def validate_device_token(session: AsyncSession, candidate: str | None) -> bool:
    """Constant-time hash compare of a presented token against the row.

    TWO forms are accepted, and both compares always run:

    1. **the exact stored value**, after trimming the candidate. This is
       the primary rule and the only one for a token an admin chose:
       ``MyT0ken!!`` is matched as ``MyT0ken!!`` and its capitals carry
       their entropy.
    2. **the canonical form** (:func:`normalize_device_token`) — but ONLY
       when the stored token is itself canonical. A generated eight-word
       phrase is, and so is a 64-hex token from an older install, so typing
       either one back stays forgiving about case, spaces and underscores
       and NOTHING is invalidated by deploying this. ``MyT0ken!!`` is not
       canonical, so no amount of re-spelling opens it.

    The canonical test is derived from the stored value, so there is no
    migration and no flag column. Both branches run every time — neither
    the candidate's shape nor the stored token's shape may be readable from
    how long this took (see :data:`_NO_CANONICAL_FORM`).

    This function does NOT throttle: it is called from gates that already
    know the request's source. :func:`_classify_device` is where a wrong
    token starts costing time."""
    exact = (candidate or "").strip()
    canonical = normalize_device_token(candidate) or ""
    if not exact and not canonical:
        return False
    row = (
        await session.execute(
            text("SELECT token, token_hash FROM household_device_tokens WHERE id = 1")
        )
    ).first()
    if row is None:
        return False
    stored_hash = getattr(row, "token_hash", None)
    if not stored_hash:
        return False
    canonical_hash = _canonical_token_hash(getattr(row, "token", None), stored_hash)
    exact_ok = secrets.compare_digest(_sha256(exact), stored_hash)
    canonical_ok = secrets.compare_digest(_sha256(canonical), canonical_hash)
    # Bitwise, not `or`: no short-circuit, so which form matched is not
    # readable from the timing.
    return bool(exact_ok | canonical_ok)


def write_device_token_file(token: str) -> Path:
    """Mirror the token to ``~/.domovoi/device-token.txt`` (0600) so
    clients on the server box — and the test harnesses — can present it
    without an admin session. Idempotent; rewritten on rotation."""
    return write_private_file(device_token_path(), token + "\n")


def read_device_token_file() -> str | None:
    try:
        token = device_token_path().read_text(encoding="utf-8").strip()
        return token or None
    except OSError:
        return None


async def ensure_device_token() -> str | None:
    """Boot hook shared by BOTH processes (core lifespan, next to the
    setup-code hook; web lifespan): make sure the household token row
    exists and that the file mirror carries it. Returns the token, or None
    when the database is unreachable or behind migrations (logged, never
    fatal — the gate then fails closed on its own)."""
    try:
        async with session_scope() as s:
            token = await ensure_device_token_row(s)
    except Exception as e:
        log.warning("device-token boot hook skipped (DB unreachable or not migrated): %s", e)
        return None
    # BYTES, not the stripped string. An older build wrote this file in
    # text mode, so on a Windows host it already ends CRLF; every Python
    # reader here strips that away, so a stripped comparison says "same"
    # and the CR survives the upgrade forever. It is not harmless:
    # `TOKEN=$(cat ~/.domovoi/device-token.txt)` — the idiom the runbook
    # publishes — strips the trailing newline but NOT the CR, so the
    # header carries a stray carriage return and simply never matches.
    # One rewrite, once, on the first boot after the upgrade.
    want = (token + "\n").encode("utf-8")
    try:
        try:
            have = device_token_path().read_bytes()
        except OSError:
            have = None
        if have != want:
            write_device_token_file(token)
    except OSError as e:  # pragma: no cover — FS trouble
        log.warning("could not write %s: %s", device_token_path(), e)
    return token


def device_token_from_request(request: Request) -> str | None:
    value = request.headers.get(DEVICE_TOKEN_HEADER.lower()) or ""
    return value.strip() or None


async def list_sessions(session: AsyncSession) -> list[dict[str, Any]]:
    """Every session row, newest first. ``expires_at`` is when it ends —
    its idle deadline or its cap, whichever is sooner (for a row from
    before the idle timeout, sooner than the old 30-day expiry it holds);
    ``last_used_at`` is its last admin action; ``live`` says whether it
    still works."""
    rows = (
        await session.execute(
            text(
                "SELECT token_hash, label, created_at, last_used_at, "
                f"LEAST(expires_at, {_IDLE_DEADLINE_SQL}) AS ends_at, "
                f"({_SESSION_LIVE_SQL}) AS live "
                "FROM admin_sessions ORDER BY created_at DESC"
            ),
            _clock_params(),
        )
    ).all()
    return [
        {
            "token_hash": r.token_hash,
            "label": r.label,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "expires_at": r.ends_at.isoformat() if r.ends_at else None,
            "last_used_at": r.last_used_at.isoformat() if r.last_used_at else None,
            "live": bool(r.live),
        }
        for r in rows
    ]


# ─── Phone grants: admin on a phone for the rest of the day (V074) ────────
#
# Owner-approved 2026-11-22; docs/SECURITY_PRIVACY.md, "Admin on a phone:
# the day's grant". After a PASSWORD sign-in on a phone (signed_in_at
# inside PHONE_GRANT_FRESH_SIGNIN_SEC), the phone may ask for a grant: 256
# random bits, bound to its device id, ending PHONE_GRANT_TTL_HOURS after
# issue whatever happens. The phone keeps it behind its biometrics and
# swaps it (with the household token and the same device id) for a fresh
# admin session when it needs a Bearer again. Only the sha256 is stored.
# The session a grant mints has no signed_in_at, so it can never mint a
# grant: a day of access needs the password, every day; and it ends when
# the grant does (hard_expires_at), whatever its idle hour says. Deleting a grant
# row (revoke, replace, password change, --reset-admin) ends the sessions
# it minted too (admin_sessions.phone_grant_id, ON DELETE CASCADE).

PHONE_GRANT_TTL_HOURS = 24
# How recently the minting session must have proved the password.
PHONE_GRANT_FRESH_SIGNIN_SEC = 300
# Grants that ended this long ago are deleted when a new one is issued
# (the table holds one row per device, so this only tidies the list).
PHONE_GRANT_PRUNE_AFTER_DAYS = 1
PHONE_GRANT_LABEL_MAX = 60
PHONE_GRANT_DEVICE_ID_MIN = 3
PHONE_GRANT_DEVICE_ID_MAX = 64

# Compared against when a device id has no grant, so the answer takes the
# same path (a constant-time compare) whether or not the id is known.
_NO_GRANT_HASH = _sha256("\x00no-phone-grant\x00" + secrets.token_hex(32))


async def signed_in_recently(session: AsyncSession, token: str | None) -> bool:
    """Whether the live session ``token`` names proved the PASSWORD within
    :data:`PHONE_GRANT_FRESH_SIGNIN_SEC`. ``signed_in_at`` is stamped only
    by a password sign-in (login, setup, a password change); an admin
    action, a resume or a grant exchange never moves it, so a kept-alive
    or stolen Bearer is stale five minutes after its sign-in. A stamp from
    the future past the clock slack is not trusted."""
    if not token:
        return False
    row = (
        await session.execute(
            text(
                "SELECT 1 FROM admin_sessions WHERE token_hash = :h "
                f"AND {_SESSION_LIVE_SQL} AND signed_in_at IS NOT NULL "
                "AND signed_in_at > now() - make_interval(secs => :fresh) "
                "AND signed_in_at <= now() + make_interval(secs => :slack_sec)"
            ),
            {
                "h": _sha256(token),
                "fresh": float(PHONE_GRANT_FRESH_SIGNIN_SEC),
                **_clock_params(),
            },
        )
    ).first()
    return row is not None


async def session_live_by_hash(session: AsyncSession, token_hash: str) -> bool:
    """Whether the session stored as ``token_hash`` is still live (its idle
    hour, the 90-day cap, its grant's end). Read-only. For a long-lived
    socket that keeps only the hash of the Bearer that opened it (the
    support session, domovoi/support_sessions.py)."""
    row = (
        await session.execute(
            text(f"SELECT 1 FROM admin_sessions WHERE token_hash = :h AND {_SESSION_LIVE_SQL}"),
            {"h": token_hash, **_clock_params()},
        )
    ).first()
    return row is not None


async def stamp_admin_activity_by_hash(token_hash: str) -> bool:
    """:func:`stamp_admin_activity` for a caller that holds only the hash:
    restart the idle hour of the live session ``token_hash`` names."""
    async with session_scope() as s:
        row = (
            await s.execute(
                text(
                    "UPDATE admin_sessions SET last_used_at = now(), "
                    f"expires_at = {_DEADLINE_FROM_NOW_SQL} "
                    f"WHERE token_hash = :h AND {_SESSION_LIVE_SQL} RETURNING 1"
                ),
                {"h": token_hash, **_clock_params()},
            )
        ).first()
    return row is not None


async def session_label(session: AsyncSession, token_hash: str) -> str | None:
    """The label of the session stored as ``token_hash`` (None if gone)."""
    row = (
        await session.execute(
            text("SELECT label FROM admin_sessions WHERE token_hash = :h"), {"h": token_hash}
        )
    ).first()
    return row.label if row is not None else None


async def issue_phone_grant(
    session: AsyncSession, device_id: str, label: str
) -> tuple[str, datetime]:
    """Mint a grant for ``device_id``, replacing any it had (and with it
    the sessions the old one minted). Returns ``(grant, expires_at)``; the
    raw grant exists nowhere else. The caller has checked the admin
    Bearer, its freshness and the household token."""
    await session.execute(
        text(
            "DELETE FROM admin_phone_grants WHERE device_id = :d "
            "OR expires_at < now() - make_interval(days => :prune)"
        ),
        {"d": device_id, "prune": int(PHONE_GRANT_PRUNE_AFTER_DAYS)},
    )
    grant = secrets.token_hex(32)  # 256 bits
    row = (
        await session.execute(
            text(
                "INSERT INTO admin_phone_grants (grant_hash, device_id, label, expires_at) "
                "VALUES (:h, :d, :label, now() + make_interval(hours => :ttl)) "
                "RETURNING expires_at"
            ),
            {
                "h": _sha256(grant),
                "d": device_id,
                "label": label,
                "ttl": int(PHONE_GRANT_TTL_HOURS),
            },
        )
    ).one()
    return grant, row.expires_at


PhoneGrantRefusal = Literal["invalid", "expired"]


async def exchange_phone_grant(
    session: AsyncSession, grant: str, device_id: str, *, max_session_sec: int | None = None
) -> tuple[str, datetime] | PhoneGrantRefusal:
    """Swap a grant for a fresh admin session labelled ``phone: <label>``.

    The row is found by ``device_id`` and its hash compared in constant
    time, so a grant presented with another device's id is refused exactly
    like a wrong grant (``"invalid"``). A matching grant past its end is
    deleted and answers ``"expired"``. On success the grant's
    ``last_used_at`` is stamped and ``(token, grant_expires_at)`` returned.
    The row is locked for the swap, so a revoke racing it either lands
    first (refused) or after (and ends the new session with the grant).
    ``max_session_sec``: the session ends that soon at the latest, whatever
    is left of the grant (away chat's one-turn session: 15 minutes)."""
    row = (
        await session.execute(
            text(
                "SELECT id, grant_hash, label, expires_at, (expires_at > now()) AS live "
                "FROM admin_phone_grants WHERE device_id = :d FOR UPDATE"
            ),
            {"d": device_id},
        )
    ).first()
    stored = row.grant_hash if row is not None else _NO_GRANT_HASH
    if not hmac.compare_digest(_sha256(grant), stored) or row is None:
        return "invalid"
    if not row.live:
        await session.execute(
            text("DELETE FROM admin_phone_grants WHERE id = :id"), {"id": row.id}
        )
        return "expired"
    await session.execute(
        text("UPDATE admin_phone_grants SET last_used_at = now() WHERE id = :id"),
        {"id": row.id},
    )
    hard = row.expires_at
    if max_session_sec is not None:
        from datetime import timedelta, timezone

        hard = min(hard, datetime.now(timezone.utc) + timedelta(seconds=max_session_sec))
    token = await create_session(
        session, label=f"phone: {row.label}", phone_grant_id=row.id,
        hard_expires_at=hard, device_id=device_id,
    )
    return token, row.expires_at


async def revoke_phone_grant_by_secret(session: AsyncSession, grant: str) -> bool:
    """The phone's own sign-out: delete the grant it holds (and the
    sessions it minted). Whether one existed is for the log only."""
    row = (
        await session.execute(
            text("DELETE FROM admin_phone_grants WHERE grant_hash = :h RETURNING 1"),
            {"h": _sha256(grant)},
        )
    ).first()
    return row is not None


async def revoke_phone_grant(session: AsyncSession, grant_id: int) -> bool:
    """An admin's revoke from the dashboard list."""
    row = (
        await session.execute(
            text("DELETE FROM admin_phone_grants WHERE id = :id RETURNING 1"),
            {"id": grant_id},
        )
    ).first()
    return row is not None


async def revoke_all_phone_grants(
    session: AsyncSession, keep_token_hash: str | None = None
) -> int:
    """Delete every grant (an admin password change). The session making
    the change is kept even when a grant minted it: it is detached first,
    so the cascade does not end the session that just proved the
    password."""
    if keep_token_hash is not None:
        await session.execute(
            text("UPDATE admin_sessions SET phone_grant_id = NULL WHERE token_hash = :h"),
            {"h": keep_token_hash},
        )
    result = await session.execute(text("DELETE FROM admin_phone_grants RETURNING 1"))
    return len(result.all())


async def list_phone_grants(session: AsyncSession) -> list[dict[str, Any]]:
    """Every grant, newest first: never the hash, never the secret."""
    rows = (
        await session.execute(
            text(
                "SELECT id, device_id, label, created_at, expires_at, last_used_at, "
                "(expires_at > now()) AS live FROM admin_phone_grants "
                "ORDER BY created_at DESC, id DESC"
            )
        )
    ).all()
    return [
        {
            "id": int(r.id),
            "device_id": r.device_id,
            "label": r.label,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "expires_at": r.expires_at.isoformat() if r.expires_at else None,
            "last_used_at": r.last_used_at.isoformat() if r.last_used_at else None,
            "live": bool(r.live),
        }
        for r in rows
    ]


async def reset_admin() -> str:
    """``--reset-admin`` on a house that was never claimed, and on a Mac
    (every other claimed house arms a reset code instead,
    :mod:`domovoi.admin_reset`): drop the credential
    and every session, regenerate + persist a fresh setup code. Returns
    the new code (the CLI prints it only to a terminal). The install is
    back in the pre-setup state: the daily surface keeps its LAN grace,
    the security tier (:func:`require_admin_security`) stays closed until
    setup completes again."""
    async with session_scope() as s:
        await s.execute(text("DELETE FROM admin_sessions"))
        await s.execute(text("DELETE FROM admin_phone_grants"))
        await s.execute(text("DELETE FROM admin_auth"))
    from domovoi import admin_reset  # imports this module

    admin_reset.cancel("--reset-admin")
    code = generate_setup_code()
    write_setup_code(code)
    return code


# ─── Request-side extraction + the shared gate ────────────────────────────


def bearer_token(request: Request) -> str | None:
    auth = request.headers.get("authorization") or ""
    if not auth.lower().startswith("bearer "):
        return None
    return auth[7:].strip() or None


def cookie_token(request: Request) -> str | None:
    """The browser's session cookie as sent: its own secret since V028
    (:func:`issue_session_cookie`), never the Bearer."""
    return request.cookies.get(COOKIE_NAME) or None


def request_source(request: Request) -> str:
    """Backoff / rate-limit identity for a request.

    ``X-Forwarded-For`` is honored ONLY when the immediate transport peer
    is in :data:`TRUSTED_PROXIES` — otherwise the header is client-supplied
    and spoofable, and trusting it would let a LAN attacker rotate XFF for
    an unbounded supply of fresh zero-failure throttle buckets (defeating
    login backoff and the outbound-fetch limiter). The default trusts
    loopback only (the web process on the same box forwards each dashboard
    caller's real address); every other peer keys on itself. A legit
    reverse proxy is added to ``TRUSTED_PROXIES`` by the operator, at which
    point its forwarded client becomes the key."""
    peer = request.client.host if request.client else "unknown"
    fwd = request.headers.get("x-forwarded-for")
    if fwd and proxy_trusted(peer):
        return fwd.split(",")[0].strip()
    return peer


CheckResult = Literal["ok", "pre-setup", "no-auth", "cookie-only", "invalid"]


# How long a caller is told to wait when the credential check itself could
# not run (the database did not answer).
AUTH_UNAVAILABLE_RETRY_SEC = 5


class AuthCheckUnavailable(HTTPException):
    """The credential check could not run: the database did not answer
    (a restart, "too many clients"). Answered ``503`` with ``Retry-After``
    instead of the ``401`` it used to fall into: that ``401`` was byte for
    byte the wrong-token answer, so a phone or a dashboard holding a GOOD
    household token took a database blip for "this server no longer knows
    you" and stopped sending it (review S-T2, 2026-10-17). Still fail-closed:
    nothing is let through, and a WebSocket gate refuses the socket. Says
    nothing about the credential."""

    def __init__(self) -> None:
        super().__init__(
            status_code=503,
            detail="auth check unavailable — the server could not check credentials just now; try again shortly",
            headers={"Retry-After": str(AUTH_UNAVAILABLE_RETRY_SEC)},
        )


async def check_admin_request(
    request: Request, session: AsyncSession | None = None, *, activity: bool = False
) -> CheckResult:
    """Classify a request against the admin tier.

    ``activity=True`` is for the admin WRITE gates only: when the request
    is also a write (:func:`is_admin_activity`), a live Bearer's idle hour
    restarts once the response is a success (2xx, CORE-42:
    :class:`AdminActivityMiddleware`). Every other caller — reads, probes, the device tier, sockets
    — leaves the default, and the check moves nothing.

    * ``ok`` — live Bearer session (its idle hour restarts when this is
      an admin action that succeeds).
    * ``pre-setup`` — no admin credential exists yet; the caller decides
      whether its surface keeps the open LAN-trust grace or fails
      closed (plugin management does, design §7.1).
    * ``cookie-only`` — no/invalid Bearer but the dashboard cookie is
      present: enough to RENDER GET state, never to mutate (§7.3 CSRF).
    * ``no-auth`` / ``invalid`` — nothing usable.
    """

    async def _check(s: AsyncSession) -> CheckResult:
        if not await has_admin_auth(s):
            return "pre-setup"
        token = bearer_token(request)
        if token is not None:
            if await validate_token(s, token):
                # An admin write earns its stamp only once it succeeded
                # (CORE-42): noted here, stamped by AdminActivityMiddleware.
                if activity and is_admin_activity(request):
                    _note_admin_activity(request, token)
                return "ok"
            # An invalid Bearer with a valid cookie alongside still
            # classifies as invalid — the caller sent broken credentials.
            return "invalid"
        cookie = cookie_token(request)
        # The browser cookie is its own secret, checked against the row's
        # cookie_hash: never a Bearer (review finding 4, 2026-10-14).
        if cookie is not None and await validate_cookie(s, cookie):
            return "cookie-only"
        return "no-auth" if cookie is None else "invalid"

    try:
        if session is not None:
            return await _check(session)
        async with session_scope() as s:
            return await _check(s)
    except AuthCheckUnavailable:
        raise
    except Exception as e:  # DB down ⇒ fail closed, as "try again", not "wrong"
        log.warning("admin check failed: %s", e)
        raise AuthCheckUnavailable() from e


async def request_is_proven_admin(request: Request | None) -> bool:
    """Whether ``request`` comes from a PROVEN admin, for an answer's
    wording only (``Context.proven_admin``, N1): True exactly when
    :func:`check_admin_request` says ``"ok"`` — a live Bearer session.

    Never ``"cookie-only"`` (the cookie only renders), never
    ``"pre-setup"`` (no admin exists yet: nobody has proven anything), and
    a check that can't run (:class:`AuthCheckUnavailable`, anything else)
    is False. Asked once per turn and never cached, so a session that
    ended is a member from the next turn. It moves no idle clock (the
    check runs with ``activity=False``). It authorizes nothing: every
    admin action keeps its own gate."""
    if request is None:
        return False
    try:
        return await check_admin_request(request) == "ok"
    except Exception:  # noqa: BLE001 — can't tell: a member
        return False


async def require_admin_mutation(request: Request) -> None:
    """Dependency for gated MUTATING endpoints (§7.3 list): Bearer-only.
    Keeps the pre-setup LAN-trust grace (daily surfaces work on a fresh
    install; plugin management uses :func:`domovoi.auth.require_admin`
    which fails closed instead). A valid cookie without a Bearer is 403
    — cookies never authorize mutations. A write that passes is an
    admin action: it restarts the session's idle hour."""
    result = await check_admin_request(request, activity=True)
    if result in ("ok", "pre-setup"):
        return
    if result == "cookie-only":
        raise HTTPException(
            status_code=403,
            detail=(
                "mutations require Authorization: Bearer — the dashboard "
                "cookie only renders GET state"
            ),
        )
    raise HTTPException(status_code=401, detail="admin session required")


async def require_admin_read(request: Request) -> None:
    """Dependency for gated GET endpoints (config reads carry secrets,
    §7.3): Bearer OR the dashboard cookie renders state. Same pre-setup
    grace as the mutation gate."""
    result = await check_admin_request(request)
    if result in ("ok", "pre-setup", "cookie-only"):
        return
    raise HTTPException(status_code=401, detail="admin session required")


async def require_admin_bearer_read(request: Request) -> None:
    """Dependency for admin GETs that hand out a SECRET a person still
    needs before setup is finished: a prepared satellite card's setup
    network key and console password, and the card files that can be
    traded for that key (security review round 7, R7-ROUTE-2).

    Bearer-only after setup, like :func:`require_admin_security_read`
    (the 2026-10-14 rule: the dashboard cookie reaches every port of its
    host, so a cookie must never read a secret; a cookie alone is 403, and
    a reloaded tab takes its Bearer back through ``POST /api/auth/resume``).
    Unlike that gate it keeps the pre-setup grace, because the card itself
    is prepared on the grace (``require_admin_mutation``) and there is no
    cookie to replay before an admin exists. It moves no idle clock."""
    result = await check_admin_request(request)
    if result in ("ok", "pre-setup"):
        return
    if result == "cookie-only":
        raise HTTPException(
            status_code=403,
            detail=(
                "this needs the admin sign-in in this tab (Authorization: "
                "Bearer) — the dashboard cookie does not read it"
            ),
        )
    raise HTTPException(status_code=401, detail="admin session required")


# ─── The security tier: admin, fail-closed before setup ───────────────────

_SECURITY_TIER_PRE_SETUP_DETAIL = (
    "auth not configured — complete the first-run admin setup before "
    "using this endpoint (it changes what the server runs or trusts)"
)


async def require_admin_security(request: Request) -> None:
    """Dependency for the SECURITY-TIER mutations: config write, service
    restart, satellite code push, pairing preseed / reset, satellite
    delete, device-token rotation. Bearer-only like
    :func:`require_admin_mutation`, but with NO pre-setup grace: 501 until
    an admin password exists, the posture plugin management has always
    had (:mod:`domovoi.auth`). ``--reset-admin`` returns the install to
    the pre-setup state, so it reopens only the daily surface. A write
    that passes is an admin action: it restarts the session's idle hour."""
    result = await check_admin_request(request, activity=True)
    if result == "ok":
        return
    if result == "pre-setup":
        raise HTTPException(status_code=501, detail=_SECURITY_TIER_PRE_SETUP_DETAIL)
    if result == "cookie-only":
        raise HTTPException(
            status_code=403,
            detail=(
                "mutations require Authorization: Bearer — the dashboard "
                "cookie only renders GET state"
            ),
        )
    raise HTTPException(status_code=401, detail="admin session required")


async def require_admin_security_read(request: Request) -> None:
    """The read half of the security tier: showing the household device
    token, and the command recordings (their list and their audio).
    BEARER-ONLY since 2026-10-14 (review round 2): the dashboard cookie
    reaches every port of its host, so a cookie that read these would hand
    the household token to any other service on the box (and, before the
    idle timeout, a replayed cookie kept its session alive up to the
    90-day cap; a cookie moves nothing now). A reloaded tab inside the
    reload window takes its Bearer back (``POST /api/auth/resume``); past
    it the tab is view only, and these say "sign in again". 501 before
    setup — the token has no value while everything is open, and it is
    rotated the moment setup completes, so nothing read earlier survives."""
    result = await check_admin_request(request)
    if result == "ok":
        return
    if result == "pre-setup":
        raise HTTPException(status_code=501, detail=_SECURITY_TIER_PRE_SETUP_DETAIL)
    if result == "cookie-only":
        raise HTTPException(
            status_code=403,
            detail=(
                "this needs the admin sign-in in this tab (Authorization: "
                "Bearer) — the dashboard cookie does not read it"
            ),
        )
    raise HTTPException(status_code=401, detail="admin session required")


# ─── The device tier: household token OR admin Bearer ─────────────────────

DeviceCheckResult = Literal[
    "ok", "admin", "pre-setup", "no-auth", "cookie-only", "invalid", "throttled"
]


# The wrong-token ledger of ``?device_token=`` is kept apart from the
# header's and the sockets' (CORE-27): over plain http a browser says
# nothing about where an ``<img>`` came from, so another site's page can
# send wrong query tokens from a household member's own address.
_QUERY_LEDGER = "query:"
# And a query token a browser marks as coming from another site: it may be
# the server switcher's own picture, so it is judged, but on a ledger only
# such requests share.
_OTHER_SITE_LEDGER = "othersite:"


def _from_another_sites_page(conn: Any) -> bool:
    """Whether a browser says a page that is not on the home network made
    this request with an ``Origin`` (every socket and CORS request has one;
    a header token cannot cross origins without it). Such a page cannot know
    the household token, so what it presents is neither looked at nor
    charged to the address it came from (CORE-27). Clients that are not
    browsers send no ``Origin``."""
    headers = getattr(conn, "headers", None) or {}
    origin = (headers.get("origin") or "").strip()
    if not origin:
        return False
    try:
        return not origin_allowed(origin)
    except ValueError:  # not a URL at all
        return True


def query_token_ledger(request: Any) -> str:
    """Which ledger a ``?device_token=`` is counted on. A picture or a video
    loaded by URL has no ``Origin``; on https and localhost the browser
    still says ``Sec-Fetch-Site: cross-site``, for another site's ``<img>``
    and for the server switcher's alike."""
    site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    return _OTHER_SITE_LEDGER if site == "cross-site" else _QUERY_LEDGER


async def _classify_device(
    conn: Any, presented: str | None, session: AsyncSession | None, *,
    ledger: str = "",
) -> DeviceCheckResult:
    """Shared body of :func:`check_device_request` and
    :func:`check_device_websocket`. ``conn`` only has to provide the
    ``headers`` / ``cookies`` / ``client`` surface ``check_admin_request``
    and :func:`request_source` read, which both ``Request`` and
    ``WebSocket`` do.

    This is also where a wrong household token starts costing time
    (:data:`DEVICE_TOKEN_BACKOFF`). The rules, in the order they matter:

    * only a token that was actually PRESENTED and turned out to be wrong
      is charged — a request with no token at all is not a guess;
    * a token sent by another site's page is not looked at and not charged
      (:func:`_from_another_sites_page`), and ``ledger`` keeps one way of
      presenting from using up another's allowance (:data:`_QUERY_LEDGER`);
    * the attempt is reserved BEFORE the DB read, the same trick
      :func:`enforce_login_backoff` uses, so a burst of parallel guesses
      cannot all slip past the check before any of them is recorded;
    * a request that ALSO carries a live admin Bearer (or that lands on a
      pre-setup install) releases the reservation: the dashboard holding a
      stale token beside a good session is not guessing, and charging it
      would let the device tier lock an admin out of their own page;
    * while a source is throttled its token is not even looked at, and the
      throttled attempt adds nothing to the ladder — otherwise a client
      that retries on a timer could never drain its own backoff.
    """

    # A check the database could not answer is not a wrong token: whatever
    # it reserved on the ledger is handed back (release), never counted.
    pending: list[str] = []

    async def _check(s: AsyncSession) -> DeviceCheckResult:
        source = ledger + request_source(conn)
        throttled = False
        reserved = False
        if presented is not None and not _from_another_sites_page(conn):
            if DEVICE_TOKEN_BACKOFF.retry_after(source) > 0:
                throttled = True
            else:
                DEVICE_TOKEN_BACKOFF.reserve(source)
                reserved = True
                pending.append(source)
                if await validate_device_token(s, presented):
                    DEVICE_TOKEN_BACKOFF.record_success(source)
                    _note_device_token_ok(conn)
                    return "ok"
                # Judged wrong: counted NOW (review 2026-10-17, L1). Only a
                # failure of the token check itself hands the reservation
                # back; one in the admin check after it must not, or a wrong
                # guess would cost nothing whenever that check fails.
                DEVICE_TOKEN_BACKOFF.record_failure(source)
                pending.remove(source)
        admin = await check_admin_request(conn, s)
        if admin in ("ok", "pre-setup"):
            if reserved:
                DEVICE_TOKEN_BACKOFF.record_success(source)
            return "admin" if admin == "ok" else "pre-setup"
        if throttled:
            return "throttled"
        if presented is not None:
            return "invalid"
        return "cookie-only" if admin == "cookie-only" else admin

    try:
        if session is not None:
            return await _check(session)
        async with session_scope() as s:
            return await _check(s)
    except AuthCheckUnavailable:
        for source in pending:
            DEVICE_TOKEN_BACKOFF.release(source)
        raise
    except Exception as e:  # DB down ⇒ fail closed, as "try again", not "wrong"
        for source in pending:
            DEVICE_TOKEN_BACKOFF.release(source)
        log.warning("device check failed: %s", e)
        raise AuthCheckUnavailable() from e


async def check_device_request(
    request: Request, session: AsyncSession | None = None
) -> DeviceCheckResult:
    """Classify a request against the device tier.

    * ``ok`` — a valid ``X-Device-Token``.
    * ``admin`` — no (valid) device token but a live admin Bearer.
    * ``pre-setup`` — no admin credential exists yet (LAN grace).
    * ``cookie-only`` — only the dashboard cookie: renders nothing on
      this tier (the dashboard learns the token after login and sends
      the header).
    * ``no-auth`` / ``invalid`` — nothing usable / a stale token.
    * ``throttled`` — this source has presented too many wrong tokens; the
      one it sent now was not even looked at (:data:`DEVICE_TOKEN_BACKOFF`).
    """
    return await _classify_device(
        request, device_token_from_request(request), session
    )


async def check_device_credential(
    conn: Any, presented: str | None, session: AsyncSession | None = None, *,
    ledger: str = "",
) -> DeviceCheckResult:
    """:func:`check_device_request` for a household token the caller
    extracted itself — today the dashboard's ``domovoi.device-token.``
    WebSocket subprotocol, which only the web process knows how to read.
    Going through here rather than calling
    :func:`validate_device_token` directly is what keeps that transport
    behind a throttle. ``ledger`` names a separate one
    (:data:`_QUERY_LEDGER`)."""
    return await _classify_device(conn, presented, session, ledger=ledger)


# A browser WebSocket cannot set request headers, so the household token
# may ride in the query string on a WS UPGRADE only. Deliberately NOT
# accepted on HTTP routes: a query string lands in access logs, proxy
# logs and Referer headers, and every HTTP caller can set the header.
WS_TOKEN_QUERY_PARAM = "token"

# A browser's other way to send it, and the one a page should use: the
# ``domovoi.device-token-b64.<base64url(token)>`` SUBPROTOCOL, the element
# the dashboard's /ws/state and document sockets already read
# (web/backend/main.py). It travels in the handshake's
# Sec-WebSocket-Protocol header, never in the URL, so it is not in the
# browser's console when a socket fails, nor in a proxy's or the server's
# access log. base64url keeps any token a legal RFC 6455 element.
WS_DEVICE_TOKEN_SUBPROTOCOL_B64 = "domovoi.device-token-b64."


def offered_device_subprotocol(ws: Any) -> tuple[str | None, str | None]:
    """``(token, element)`` from a ``domovoi.device-token-b64.`` element in
    ``Sec-WebSocket-Protocol``, or ``(None, None)``. The element is
    returned even when it does not decode: whoever accepts the socket must
    echo exactly the string offered, or the browser drops it."""
    try:
        raw = ws.headers.get("sec-websocket-protocol") or ""
    except Exception:  # pragma: no cover — a scope without headers
        return None, None
    for offered in (part.strip() for part in raw.split(",")):
        if offered.startswith(WS_DEVICE_TOKEN_SUBPROTOCOL_B64):
            payload = offered[len(WS_DEVICE_TOKEN_SUBPROTOCOL_B64):]
            try:
                token = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode("utf-8")
            except (ValueError, UnicodeDecodeError):
                token = ""
            return (token.strip() or None), offered
    return None, None


def device_token_from_websocket(ws: Any) -> str | None:
    """The household token a WS upgrade presents: ``X-Device-Token``
    first (satellites and the Android app set it), then the
    ``domovoi.device-token-b64.`` subprotocol (a browser page), then
    ``?token=`` (older pages; a query string is logged by whatever sees the
    URL, so a page sends the subprotocol instead)."""
    header = (ws.headers.get(DEVICE_TOKEN_HEADER.lower()) or "").strip()
    if header:
        return header
    offered, _element = offered_device_subprotocol(ws)
    if offered:
        return offered
    try:
        query = (ws.query_params.get(WS_TOKEN_QUERY_PARAM) or "").strip()
    except Exception:  # pragma: no cover — scope without a query string
        return None
    return query or None


async def check_device_websocket(
    ws: Any, session: AsyncSession | None = None
) -> DeviceCheckResult:
    """:func:`check_device_request` for a WebSocket UPGRADE, with the
    subprotocol and ``?token=`` fallbacks. Same result vocabulary."""
    return await _classify_device(ws, device_token_from_websocket(ws), session)


async def websocket_device_ok(ws: Any) -> bool:
    """True when a WS upgrade may proceed on the device tier: a valid
    household token, an admin Bearer, or the pre-setup LAN grace. A
    throttled source is refused like any other bad credential — a socket
    has no status code to carry the 429 into."""
    try:
        return await check_device_websocket(ws) in ("ok", "admin", "pre-setup")
    except AuthCheckUnavailable:
        return False   # a socket has no status to carry the 503 into


async def device_websocket_still_admitted(ws: Any, admitted: DeviceCheckResult) -> bool:
    """Would the credential that opened ``ws`` on the device tier still
    open it now? For a socket that stays open (a plugin websocket): an HTTP
    caller is judged on every request, a socket only at its upgrade, so the
    upgrade's answer is re-read while it lives.

    ``admitted`` is what :func:`check_device_websocket` answered then:

    * ``ok`` — the household token it presented is still the household's
      (a rotation, including the one setup does, ends it);
    * ``admin`` — its Bearer is still a live session: inside the idle hour
      and the 90-day cap, not signed out. Read only (``activity`` stays
      off), so a socket never keeps an admin session alive;
    * ``pre-setup`` — still no admin: the LAN grace ends at setup.

    Pure reads: nothing is charged to the wrong-token backoff (the socket
    presents nothing new) and no clock moves. A database that does not
    answer raises, for the caller to judge."""
    async with session_scope() as s:
        if admitted == "ok":
            return await validate_device_token(s, device_token_from_websocket(ws))
        if admitted == "admin":
            return await has_admin_auth(s) and await validate_token(s, bearer_token(ws))
        if admitted == "pre-setup":
            return not await has_admin_auth(s)
    return False


async def check_live_mic_websocket(
    ws: Any,
) -> Literal["ok", "setup_required", "unauthorized"]:
    """The gate for a WS upgrade that carries a room's LIVE MICROPHONE —
    the phone drop-in socket (CORE-14).

    After setup it is the device tier: the household token (header or
    ``?token=``) or an admin Bearer. BEFORE setup it is closed, whatever is
    presented — the security tier's posture, not the daily surface's LAN
    grace. Nothing needed to finish setting a box up listens to a room,
    and ``--reset-admin`` (password recovery) must not quietly turn every
    room into an open microphone until someone signs in again. The
    household token exists before setup, but no client can have been
    given it (its read is security tier) and setup rotates it.

    ``setup_required`` before setup, ``unauthorized`` for anything short of
    the device tier after it, ``ok`` otherwise."""
    verdict = await live_mic_websocket_admission(ws)
    return "ok" if verdict in ("ok", "admin") else verdict


async def live_mic_websocket_admission(
    ws: Any,
) -> Literal["ok", "admin", "setup_required", "unauthorized"]:
    """:func:`check_live_mic_websocket`, saying WHICH credential let the
    socket in (``ok``: the household token; ``admin``: a Bearer), so the
    open socket can be re-checked against it (:func:`run_while_admitted`)."""
    try:
        if await check_admin_request(ws) == "pre-setup":
            return "setup_required"
        admitted = await check_device_websocket(ws)
        if admitted in ("ok", "admin"):
            return admitted
    except AuthCheckUnavailable:
        pass   # fail closed; a socket has no status to carry the 503 into
    return "unauthorized"


#: CORE-44 (round 6). How often an open live-microphone socket (the phone
#: drop-in) has the credential that opened it read again: the longest the
#: call outlives a rotated household token, a sign-out or an idled-out
#: admin session. The plugin sockets' cadence (plugin_http.WS_RECHECK_SEC).
LIVE_MIC_RECHECK_SEC = 30.0
#: Consecutive rechecks the database may fail before the call is ended.
LIVE_MIC_RECHECK_MAX_FAILURES = 3


async def run_while_admitted(
    ws: Any, admitted: DeviceCheckResult | None, work: Any, *, what: str = "socket",
    still: Any = None,
) -> None:
    """Run ``work`` (the socket's session coroutine) while re-reading the
    credential that opened ``ws`` every :data:`LIVE_MIC_RECHECK_SEC`
    (:func:`device_websocket_still_admitted`). Once it would no longer open
    the socket, the socket is closed 1008 and the session cancelled (its own
    teardown ends the call); after :data:`LIVE_MIC_RECHECK_MAX_FAILURES`
    checks the database could not answer, closed 1011 the same way.

    ``still``, when given, is a no-argument coroutine function that answers
    the recheck instead (a socket whose admission is not one device-tier
    result, such as the dashboard's state socket). It may answer a string
    instead of False: the socket is then closed 1008 with that reason (a
    kids' room listen-in names its own cause, ``not_allowed``).

    Before CORE-44 only plugin sockets were re-checked: a drop-in opened
    with a household token kept carrying the room's microphone after the
    token was rotated (a lost phone) or the admin signed out, until the
    call itself ended."""
    import asyncio

    task = asyncio.ensure_future(work)
    ended: list[int] = []

    async def _end(code: int, reason: str) -> None:
        ended.append(code)
        try:
            await ws.close(code=code, reason=reason)
        except Exception:  # noqa: BLE001 — already closed
            pass
        task.cancel()

    async def _watch() -> None:
        failures = 0
        while not task.done():
            await asyncio.sleep(LIVE_MIC_RECHECK_SEC)
            if task.done():
                return
            try:
                ok = (
                    await still() if still is not None
                    else await device_websocket_still_admitted(ws, admitted)
                )
            except Exception as e:  # noqa: BLE001 — a DB blip: judged below
                failures += 1
                log.warning("%s: credential recheck failed (%d/%d): %s", what, failures,
                            LIVE_MIC_RECHECK_MAX_FAILURES, type(e).__name__)
                if failures >= LIVE_MIC_RECHECK_MAX_FAILURES:
                    await _end(1011, "credentials could not be checked")
                    return
                continue
            failures = 0
            if isinstance(ok, str):
                log.info("%s closed: %s", what, ok)
                await _end(1008, ok[:120])
                return
            if not ok:
                log.info("%s closed: its credential no longer opens it", what)
                await _end(1008, "household device token or admin session required")
                return

    watcher = asyncio.ensure_future(_watch())
    try:
        await task
    except asyncio.CancelledError:
        if not ended:
            raise   # cancelled from outside, not by the recheck
    finally:
        watcher.cancel()


async def require_device(request: Request) -> None:
    """Dependency for the DEVICE TIER (ordinary household actions): a
    valid ``X-Device-Token`` OR an admin Bearer passes; nothing, a stale
    token or the cookie alone does not. Keeps the pre-setup LAN grace so
    a fresh install (and a throwaway test instance) works before setup.

    A source that keeps presenting wrong tokens gets 429 with a
    ``Retry-After`` instead of 401 once its backoff bites."""
    result = await check_device_request(request)
    if result in ("ok", "admin", "pre-setup"):
        return
    if result == "throttled":
        raise device_token_throttled_error(request)
    if result == "cookie-only":
        raise HTTPException(
            status_code=403,
            detail=(
                f"{DEVICE_TOKEN_HEADER} required — the dashboard cookie "
                "does not authorize device-tier actions"
            ),
        )
    raise HTTPException(
        status_code=401,
        detail=f"{DEVICE_TOKEN_HEADER} or admin session required",
    )


_DEVICE_AFTER_SETUP_DETAIL = (
    "auth not configured — complete the first-run admin setup first"
)


async def require_device_after_setup(
    request: Request, _device: None = Depends(require_device)
) -> None:
    """The device tier WITHOUT the pre-setup LAN grace — the HTTP form of
    :func:`check_live_mic_websocket`, for the phone's push-to-talk turn
    (``POST /v1/phone/voice``, domovoi/phone_voice.py), which carries a
    recording of a household member's voice the way the drop-in socket
    carries a room's microphone, and is routed like any room's turn.

    :func:`require_device` runs first (a sub-dependency, so a route that
    wears this one wears the device tier too): after setup it is the
    whole gate — the household token or an admin Bearer, 401 / 403 / 429
    as usual. Before setup it would let anyone on the LAN through; this
    answers 501 instead, the security tier's posture, so ``--reset-admin``
    never turns every phone's mic into an open door. Friend Houses'
    household routes wear it too: after ``--reset-admin`` the house still
    has friends and messages, and the grace would open them to the LAN."""
    try:
        async with session_scope() as s:
            configured = await has_admin_auth(s)
    except Exception as e:  # pragma: no cover — require_device fails first
        log.warning("device-after-setup check failed: %s", e)
        raise HTTPException(status_code=503, detail="auth check unavailable") from e
    if not configured:
        raise HTTPException(status_code=501, detail=_DEVICE_AFTER_SETUP_DETAIL)


# Query parameter carrying the household token for the one class of caller
# that cannot set a header: bytes the BROWSER fetches by URL (``<img src>``,
# ``<video src>``, ``window.open``) and the Android media loaders. Honored
# ONLY by :func:`require_device_read` — never by a gate that authorizes a
# change.
DEVICE_TOKEN_QUERY = "device_token"


# ─── The read-only media cookie (R7F-WEB-1) ───────────────────────────────
#
# The web dashboard used to put the household token itself in every media
# URL (``?device_token=``), so the token sat in history, access logs and any
# link a person copied. The dashboard's own media reads now ride this cookie
# instead, and the token stays in headers.
#
# Scope (R7F-WEB-2): the cookie opens only the GET/HEAD routes behind
# :func:`require_device_media` — the ones a page loads BY URL (pictures,
# posters, streams, raw serves, exports, downloads; the set is pinned by
# domovoi/tests/test_media_cookie.py) — plus a plugin's
# ``@device_endpoint(by_url=True)`` GETs, and every device-tier GET of a
# plugin that marks none (per plugin, SDK 1.27: domovoi/webkit.py
# enforce_route_tier). It never opens a JSON
# read the dashboard fetches with its headers (:func:`require_device_read`),
# a write, or any other gate.
#
# Value: ``<expiry unix seconds>.<base64url HMAC-SHA256>`` over a label, the
# CURRENT ``household_device_tokens.token_hash`` and the expiry, keyed by a
# random 256-bit server secret kept in ``household_settings``
# (:data:`MEDIA_COOKIE_KEY_SETTING`, minted once by whichever process needs
# it first, shared by core and web through the database). So:
#
# * the token is not in it, and the cookie cannot be brute-forced back into
#   the token offline: without the server key a guessed token predicts no
#   MAC. That matters because a cookie reaches EVERY port of this host (a
#   media server or a printer page next door receives it too), and a chosen
#   token may be weak;
# * a rotation (:func:`rotate_device_token`, :func:`set_device_token`)
#   changes ``token_hash``, which ends every cookie minted before it — no
#   list of cookies to revoke;
# * it expires on its own after :data:`MEDIA_COOKIE_MAX_AGE_SEC`.
#
# Throttle: a bad or expired cookie is NOT charged to
# :data:`DEVICE_TOKEN_BACKOFF`, deliberately. The backoff exists because a
# presented TOKEN is a guess at a 64-bit (or weaker, chosen) secret. A
# cookie is not: forging one means guessing a 256-bit HMAC under a key the
# caller never sees, and — because the key is not derived from the token —
# a forged cookie is not a way to test a token guess either, so it opens no
# side door around the ladder. The common bad cookie is a household
# browser's stale one right after a rotation (every thumbnail on its page
# at once); charging those would throttle the same browser's next, correct
# X-Device-Token. A bad cookie is simply not a credential: the request
# falls through to the query token and, without one, the usual 401.
# A source already throttled for wrong TOKENS is refused (429) only when it
# presents a token again; a cookie-only request from it still reads on a
# good cookie — accepted, since the cookie is no guess.
#
# Who sets it: the web process, on the response to any request whose
# presented household token (``X-Device-Token`` in practice; the query or
# a socket subprotocol count the same) just validated — never on an admin
# Bearer or a cookie alone (web/backend/middleware.py
# ``MediaCookieMiddleware``), when the browser's copy is missing, stale or
# past half its life. :func:`_classify_device` marks such a request in the
# ASGI scope (:data:`DEVICE_TOKEN_OK_SCOPE_KEY`); the middleware does the
# rest. The dashboard learns every media URL from an API answer, and that
# answer carried the cookie, so the first ``<img>`` after a fresh sign-in
# or a newly typed token already has it.

MEDIA_COOKIE_NAME = "domovoi_media"
MEDIA_COOKIE_MAX_AGE_SEC = 24 * 3600
# Re-minted on a validated request once less than this is left.
MEDIA_COOKIE_REFRESH_SEC = 12 * 3600
# A cookie claiming to live longer than a fresh one could is refused
# outright (clock skew allowance on top).
_MEDIA_COOKIE_SKEW_SEC = 300
MEDIA_COOKIE_METHODS = ("GET", "HEAD")
MEDIA_COOKIE_KEY_SETTING = "media_cookie_key"
_MEDIA_COOKIE_LABEL = b"domovoi-media-read-v1"
# At most this many media cookies are tried per request (one per Domovoi a
# browser talks to on this host; see :func:`media_cookie_name`).
_MEDIA_COOKIE_MAX_TRIED = 8
# The only shape a minted cookie has: up to 12 ASCII digits, a dot, and the
# 43-character unpadded base64url of a SHA-256 MAC (:func:`_media_mac`).
_MEDIA_COOKIE_SHAPE = re.compile(r"[0-9]{1,12}\.[A-Za-z0-9_-]{43}", re.ASCII)
DEVICE_TOKEN_OK_SCOPE_KEY = "domovoi.device_token_ok"


def _note_device_token_ok(conn: Any) -> None:
    """Mark ``conn`` as one whose ``X-Device-Token`` (or other presented
    household token) validated, for the web process's media-cookie
    middleware. Harmless anywhere nothing reads it (the core)."""
    try:
        conn.scope[DEVICE_TOKEN_OK_SCOPE_KEY] = True
    except Exception:  # noqa: BLE001 — a test double without a scope
        pass


def media_cookie_name(host_header: str | None) -> str:
    """The cookie's name for a server reached at ``host_header``.

    Port-qualified (``domovoi_media_6370``) because a browser sends a cookie
    to every PORT of a host: two Domovoi servers on one machine (a test
    lane beside the house) would otherwise overwrite each other's cookie on
    every call and blank each other's pictures. A host with no explicit
    port gets the bare name."""
    host = (host_header or "").strip()
    port = ""
    if host.startswith("["):  # [v6]:port
        _, _, rest = host.partition("]")
        port = rest[1:] if rest.startswith(":") else ""
    elif host.count(":") == 1:
        port = host.rsplit(":", 1)[1]
    port = port if port.isdigit() and len(port) <= 5 else ""
    return f"{MEDIA_COOKIE_NAME}_{port}" if port else MEDIA_COOKIE_NAME


def _media_mac(key: bytes, token_hash: str, expiry: int) -> str:
    msg = b"|".join((_MEDIA_COOKIE_LABEL, token_hash.encode(), str(expiry).encode()))
    digest = hmac.new(key, msg, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _media_key_bytes(value: Any) -> bytes | None:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    if not isinstance(value, dict):
        return None
    key = value.get("key")
    if not isinstance(key, str) or len(key) < 32:
        return None
    return key.encode("ascii", "ignore") or None


_MEDIA_MATERIAL_SQL = (
    "SELECT t.token_hash AS token_hash, s.value AS media_key "
    "FROM household_device_tokens t "
    "LEFT JOIN household_settings s ON s.key = :k "
    "WHERE t.id = 1"
)


async def _media_cookie_material(
    session: AsyncSession, *, mint_key: bool = False
) -> tuple[bytes, str] | None:
    """``(server key, current token_hash)``, the two inputs of every media
    cookie MAC — or None when there is no household token yet, or no key
    and ``mint_key`` is False (no cookie can have been minted then). The
    one place this feature reads the database, so DB-free tests replace
    just this."""
    row = (
        await session.execute(text(_MEDIA_MATERIAL_SQL), {"k": MEDIA_COOKIE_KEY_SETTING})
    ).first()
    if row is None or not getattr(row, "token_hash", None):
        return None
    key = _media_key_bytes(getattr(row, "media_key", None))
    if key is None and mint_key:
        # Two processes may race here: the first INSERT wins and both read
        # it back, so there is only ever one key.
        await session.execute(
            text(
                "INSERT INTO household_settings (key, value) "
                "VALUES (:k, CAST(:v AS jsonb)) ON CONFLICT (key) DO NOTHING"
            ),
            {"k": MEDIA_COOKIE_KEY_SETTING, "v": json.dumps({"key": secrets.token_urlsafe(32)})},
        )
        row = (
            await session.execute(text(_MEDIA_MATERIAL_SQL), {"k": MEDIA_COOKIE_KEY_SETTING})
        ).first()
        key = _media_key_bytes(getattr(row, "media_key", None)) if row is not None else None
    if key is None:
        return None
    return key, row.token_hash


async def issue_media_cookie(
    session: AsyncSession, *, now: float | None = None
) -> tuple[str, int] | None:
    """A fresh media cookie for the CURRENT household token:
    ``(value, max_age)``, or None when there is no token row. The caller
    must already have validated the token this browser presented (the web
    middleware only calls this for a request :func:`_classify_device`
    marked); nothing here looks at a presented credential."""
    material = await _media_cookie_material(session, mint_key=True)
    if material is None:
        return None
    key, token_hash = material
    expiry = int(now if now is not None else time.time()) + MEDIA_COOKIE_MAX_AGE_SEC
    return f"{expiry}.{_media_mac(key, token_hash, expiry)}", MEDIA_COOKIE_MAX_AGE_SEC


def _media_cookie_live_expiry(value: str | None, now: float | None = None) -> int | None:
    """The expiry a media cookie CLAIMS, when its shape is right and that
    expiry is still ahead (and no further ahead than a fresh cookie could
    be); else None. No database and no MAC: the cheap filter in front of
    both, so a cookie of the wrong shape never reaches ``int()`` or
    ``hmac.compare_digest`` (``"²"`` passes ``str.isdigit`` and then makes
    ``int`` raise; a non-ASCII MAC makes ``compare_digest`` raise
    ``TypeError``: either used to surface as a 503)."""
    raw = (value or "").strip()
    if not _MEDIA_COOKIE_SHAPE.fullmatch(raw):
        return None
    expiry = int(raw.partition(".")[0])
    t = int(now if now is not None else time.time())
    if expiry <= t or expiry > t + MEDIA_COOKIE_MAX_AGE_SEC + _MEDIA_COOKIE_SKEW_SEC:
        return None
    return expiry


def _media_cookie_checks(
    material: tuple[bytes, str], value: str, now: float | None = None
) -> int | None:
    """:func:`media_cookie_expiry` with the key and token hash already
    read, so one request reads them once however many cookies it tries."""
    expiry = _media_cookie_live_expiry(value, now)
    if expiry is None:
        return None
    key, token_hash = material
    mac = value.strip().partition(".")[2]
    if not hmac.compare_digest(_media_mac(key, token_hash, expiry), mac):
        return None
    return expiry


async def media_cookie_expiry(
    session: AsyncSession, value: str | None, *, now: float | None = None
) -> int | None:
    """The expiry of a GOOD media cookie (right shape, right MAC for the
    current token, not expired, not claiming more life than a fresh one),
    else None. Never raises on what the browser sent."""
    if _media_cookie_live_expiry(value, now) is None:
        return None
    material = await _media_cookie_material(session)
    if material is None:
        return None
    return _media_cookie_checks(material, value or "", now)


async def refresh_media_cookie(
    session: AsyncSession, current: str | None, *, now: float | None = None
) -> tuple[str, int] | None:
    """For the web middleware, on a request whose household token just
    validated: a fresh cookie ``(value, max_age)`` when ``current`` is
    missing, bad, stale (the token rotated) or has less than
    :data:`MEDIA_COOKIE_REFRESH_SEC` left — else None. Reads the key and
    the token hash ONCE for both the check and the mint."""
    material = await _media_cookie_material(session, mint_key=True)
    if material is None:
        return None
    t = now if now is not None else time.time()
    if current:
        expiry = _media_cookie_checks(material, current, t)
        if expiry is not None and expiry - t > MEDIA_COOKIE_REFRESH_SEC:
            return None
    key, token_hash = material
    expiry = int(t) + MEDIA_COOKIE_MAX_AGE_SEC
    return f"{expiry}.{_media_mac(key, token_hash, expiry)}", MEDIA_COOKIE_MAX_AGE_SEC


def presented_media_cookies(conn: Any) -> list[str]:
    """Every media cookie the request carries (one per Domovoi port the
    browser holds one for), capped at :data:`_MEDIA_COOKIE_MAX_TRIED`.
    The one named for THIS request's own port (:func:`media_cookie_name`
    of its Host) comes first, so a pile of other ``domovoi_media_*``
    cookies can never push it past the cap."""
    try:
        cookies = conn.cookies
    except Exception:  # noqa: BLE001 — a scope without headers
        return []
    try:
        own = media_cookie_name(conn.headers.get("host"))
    except Exception:  # noqa: BLE001 — no headers to read
        own = None
    first = cookies.get(own) if own else None
    found = [first] if first else []
    found += [
        v for k, v in cookies.items()
        if k != own and (k == MEDIA_COOKIE_NAME or k.startswith(MEDIA_COOKIE_NAME + "_")) and v
    ]
    return found[:_MEDIA_COOKIE_MAX_TRIED]


async def media_cookie_passes(request: Request) -> bool:
    """Whether ``request`` carries a good media cookie. Says nothing about
    the method: :func:`require_device_media` checks that first, and no other
    gate calls this. Cookies of the wrong shape or already expired are
    dropped before the database is asked; the rest share ONE read of the
    key and token hash. A database that does not answer is 503, as for
    every other credential check — never a silent 401."""
    values = [v for v in presented_media_cookies(request) if _media_cookie_live_expiry(v)]
    if not values:
        return False
    try:
        async with session_scope() as s:
            material = await _media_cookie_material(s)
    except Exception as e:  # DB down ⇒ fail closed, as "try again"
        log.warning("media cookie check failed: %s", e)
        raise AuthCheckUnavailable() from e
    if material is None:
        return False
    return any(_media_cookie_checks(material, v) is not None for v in values)


async def _device_read_gate(request: Request, *, media_cookie: bool) -> None:
    """The shared body of :func:`require_device_read` and
    :func:`require_device_media`; only ``media_cookie`` differs."""
    result = await check_device_request(request)
    if result in ("ok", "admin", "pre-setup", "cookie-only"):
        return
    # The media cookie: GET/HEAD only, and only on the media gate
    # (require_device_read, require_device and every admin gate never look
    # at it). "throttled" only arises when this request ALSO presented a
    # token: then the answer stays the 429. A cookie-only request from a
    # throttled source is not "throttled" here and reads on a good cookie
    # (accepted: no guess).
    if (
        media_cookie
        and result != "throttled"
        and request.method in MEDIA_COOKIE_METHODS
        and await media_cookie_passes(request)
    ):
        return
    candidate = (request.query_params.get(DEVICE_TOKEN_QUERY) or "").strip()
    if candidate and result != "throttled":
        # Through the classifier, not straight to validate_device_token:
        # the query is a full-strength presentation of the household token
        # and has to sit behind the same backoff as the header.
        ledger = query_token_ledger(request)
        result = await check_device_credential(request, candidate, ledger=ledger)
        if result in ("ok", "admin", "pre-setup", "cookie-only"):
            return
        if result == "throttled":
            raise device_token_throttled_error(request, ledger=ledger)
    if result == "throttled":
        raise device_token_throttled_error(request)
    raise HTTPException(
        status_code=401,
        detail=f"{DEVICE_TOKEN_HEADER} or admin session required",
    )


async def require_device_read(request: Request) -> None:
    """Dependency for DEVICE-TIER READS — the household's read half: the
    GETs of chat threads, documents, lists, calendar, people, rooms and the
    like, which the dashboard FETCHES with its headers.

    Accepts everything :func:`require_device` does, plus two credentials a
    read may safely take and a mutation may not:

    * the **dashboard cookie** — a GET that only renders bytes carries no
      CSRF risk (that is why ``require_admin_read`` accepts it too), and a
      browser that has just reloaded holds the cookie and nothing else
      until the operator signs in again;
    * ``?device_token=`` — the household token in the query. It is the
      same secret either way; putting it in a URL costs referrer/-log
      exposure, which is why nothing that writes will look at it. Kept for
      the phone apps and a dashboard pointed at ANOTHER server.

    NOT the read-only media cookie (R7F-WEB-2): that opens only the routes
    a page loads by URL, which wear :func:`require_device_media`.

    Nothing here loosens :func:`require_device`: no credential at all is
    still 401.
    """
    await _device_read_gate(request, media_cookie=False)


async def require_device_media(request: Request) -> None:
    """Dependency for the household reads a page loads BY URL — an
    ``<img>``, ``<video>``, ``<audio>``, ``window.open`` or download link,
    which cannot carry a header: thumbnails, posters, video streams, raw
    image and document serves, document and draft exports, file and
    audiobook downloads, chat uploads and attachments, wake-word clips
    (R7F-WEB-2). The set is pinned by ``domovoi/tests/test_media_cookie.py``
    so adding one is a deliberate act.

    Everything :func:`require_device_read` accepts, plus the read-only
    **media cookie** (:func:`issue_media_cookie`) on GET/HEAD — what the
    web dashboard's own media requests carry instead of the token in the
    URL (R7F-WEB-1). It is not the token and cannot be turned back into
    it, and no other gate reads it.
    """
    await _device_read_gate(request, media_cookie=True)


# ─── The chat-tool callback tier: a per-boot shared secret ────────────────

# Minted once per process start by :func:`chat_callback_secret`. It is NOT
# persisted: the value only has to outlive the tool sources generated from
# it, and those are regenerated whenever the tool surface is resynced.
_CHAT_CALLBACK_SECRET: str | None = None


def chat_callback_secret() -> str:
    """The secret this boot embeds in the generated chat proxy-tool source
    (``letta_tools._proxy_source``) and expects back on
    ``POST /v1/admin/chat-tool``.

    Minted lazily on first use and stable for the life of the process. A
    restart mints a fresh one, so the tool sources have to be regenerated
    (``POST /v1/admin/chat/resync``, which every plugin lifecycle change
    already runs) before chat tools work again — that is the price of the
    secret never touching disk."""
    global _CHAT_CALLBACK_SECRET
    if _CHAT_CALLBACK_SECRET is None:
        _CHAT_CALLBACK_SECRET = secrets.token_hex(32)
    return _CHAT_CALLBACK_SECRET


def reset_chat_callback_secret() -> str:
    """Mint a fresh secret (tests; a deliberate re-key). Returns it."""
    global _CHAT_CALLBACK_SECRET
    _CHAT_CALLBACK_SECRET = None
    return chat_callback_secret()


def chat_callback_from_request(request: Request) -> str | None:
    value = request.headers.get(CHAT_CALLBACK_HEADER.lower()) or ""
    return value.strip() or None


async def require_chat_callback(request: Request) -> None:
    """Dependency for the chat agent's callback endpoint: the caller must
    present this boot's :func:`chat_callback_secret` in
    ``X-Chat-Callback``. The agent's tools run in Letta's own sandbox on
    the LAN, so they can't hold an admin Bearer — the secret is what
    distinguishes tool source THIS core generated from anything else that
    can reach the port. Constant-time compare; 401 otherwise."""
    presented = chat_callback_from_request(request)
    if presented is not None and secrets.compare_digest(
        presented, chat_callback_secret()
    ):
        return
    raise HTTPException(
        status_code=401,
        detail=f"{CHAT_CALLBACK_HEADER} required — regenerate the chat tools",
    )


# ─── Per-source login backoff (in-memory, §7.3) ───────────────────────────


class LoginBackoff:
    """Exponential per-source failed-login throttle. In-memory by design
    (restart resets — accepted in §7.3; argon2id keeps offline guessing
    expensive). Per SOURCE, never shared: host A hammering the endpoint
    can't lock out host B.

    A GLOBAL sliding-window ceiling sits on top as a v1 backstop: because
    the per-source backoff can be sidestepped by an attacker who rotates
    the source key, ``retry_after`` also throttles once aggregate failures
    within :data:`GLOBAL_LOGIN_WINDOW_SEC` cross
    :data:`GLOBAL_LOGIN_MAX_FAILURES`, until the window drains. Since
    security review round 7 (R7-ROUTE-12) the tripped ceiling holds back
    only the networks (an IPv6 /64, an IPv4 address) that failed inside
    the window; the rest share :data:`GLOBAL_LOGIN_RESERVE` slots per
    window, one per network. A ``trusted`` caller (a paired browser: the
    household token or a live admin cookie) is counted against its own
    ceiling, :data:`GLOBAL_LOGIN_PAIRED_MAX_FAILURES`, which unpaired
    failures never fill.

    Two knobs exist for the second user of this class, the household
    device-token throttle (:data:`DEVICE_TOKEN_BACKOFF`); both default to
    the login's behaviour, so the login instance is unchanged:

    * ``free_attempts`` — failures charged nothing before the doubling
      starts.
    * ``global_ceiling`` — whether the aggregate backstop applies at all.
    """

    def __init__(
        self, *, free_attempts: int = 0, global_ceiling: bool = True
    ) -> None:
        self.free_attempts = free_attempts
        self.global_ceiling = global_ceiling
        # source → (consecutive_failures, last_failure_monotonic)
        self._failures: dict[str, tuple[int, float]] = {}
        # Monotonic timestamps of recent failures from UNPAIRED callers
        # (any source) for the global ceiling. Pruned to the window on
        # read/write.
        self._global: list[float] = []
        # The same for PAIRED callers (the household token or a live admin
        # cookie), against their own, higher ceiling (R7-ROUTE-12), so a
        # LAN host spraying without a credential never holds them, and a
        # household-token holder cycling addresses is still capped.
        self._paired: list[float] = []
        # source -> (the timestamp of its outstanding reservation, whether
        # it was counted against the paired ceiling)
        self._reserved: dict[str, tuple[float, bool]] = {}
        # source -> the last-failure time before its reservation, so a
        # released attempt leaves the wait where it was
        self._prior_last: dict[str, float] = {}
        # network -> when it drew on the reserve (R7-ROUTE-12), one slot per
        # IPv6 /64 or IPv4 address, pruned to the window like the failures.
        self._reserve_used: dict[str, float] = {}
        # network -> its last failure, so "failed in the window" is one
        # lookup, not a scan of every source that ever failed (R7F-ROUTES-2).
        self._net_last: dict[str, float] = {}
        self._swept_at = 0.0

    @staticmethod
    def _network(source: str) -> str:
        """What a reserve slot and "failed in the window" are counted per:
        an IPv6 source's /64 (one host can hold a whole /64 and pick a new
        address for every try), an IPv4 address as itself, anything else
        (a test's name) as itself."""
        try:
            ip = ipaddress.ip_address(source)
        except ValueError:
            return source
        if isinstance(ip, ipaddress.IPv6Address):
            if ip.ipv4_mapped is not None:
                return str(ip.ipv4_mapped)
            return str(ipaddress.ip_network(f"{ip}/64", strict=False))
        return str(ip)

    def _prune_global(self, now: float) -> None:
        cutoff = now - GLOBAL_LOGIN_WINDOW_SEC
        if self._global and self._global[0] < cutoff:
            self._global = [t for t in self._global if t >= cutoff]
        if self._paired and self._paired[0] < cutoff:
            self._paired = [t for t in self._paired if t >= cutoff]
        for net in [n for n, t in self._reserve_used.items() if t < cutoff]:
            del self._reserve_used[net]
        if now - self._swept_at >= LOGIN_SWEEP_SEC:
            self._swept_at = now
            for net in [n for n, t in self._net_last.items() if t < cutoff]:
                del self._net_last[net]
            forget = now - LOGIN_FORGET_AFTER_SEC
            for src in [s for s, (_n, last) in self._failures.items()
                        if last < forget and s not in self._reserved]:
                del self._failures[src]
                self._prior_last.pop(src, None)

    def _tripped(self, now: float) -> bool:
        if not self.global_ceiling:
            return False
        self._prune_global(now)
        return len(self._global) >= GLOBAL_LOGIN_MAX_FAILURES

    def _failed_in_window(self, source: str, now: float) -> bool:
        """Whether this source's network (``_network``) has a failure in the
        window: a new address inside the same /64 is not a fresh source."""
        last = self._net_last.get(self._network(source))
        return last is not None and last >= now - GLOBAL_LOGIN_WINDOW_SEC

    def _renet(self, source: str) -> None:
        """Recompute the last failure of ``source``'s network after one of
        its sources was cleared (a success, a released attempt). A scan,
        but only on those paths, which a guesser can't drive."""
        net = self._network(source)
        lasts = [last for src, (_n, last) in self._failures.items() if self._network(src) == net]
        if lasts:
            self._net_last[net] = max(lasts)
        else:
            self._net_last.pop(net, None)

    def _global_retry_after(self, source: str, now: float, trusted: bool) -> float:
        if not self.global_ceiling:
            return 0.0
        if trusted:
            # The paired callers' own ceiling.
            self._prune_global(now)
            if len(self._paired) < GLOBAL_LOGIN_PAIRED_MAX_FAILURES:
                return 0.0
            return max(0.0, (self._paired[0] + GLOBAL_LOGIN_WINDOW_SEC) - now)
        if not self._tripped(now):
            return 0.0
        if not self._failed_in_window(source, now):
            net = self._network(source)
            if net in self._reserve_used or len(self._reserve_used) < GLOBAL_LOGIN_RESERVE:
                return 0.0
            # The reserve is spent too: until its oldest use ages out (or,
            # with no reserve at all, until the ceiling drains).
            if self._reserve_used:
                oldest = min(self._reserve_used.values())
                return max(0.0, (oldest + GLOBAL_LOGIN_WINDOW_SEC) - now)
        # Ceiling tripped — blocked until the oldest in-window failure ages
        # out and drops the count back under the ceiling.
        return max(0.0, (self._global[0] + GLOBAL_LOGIN_WINDOW_SEC) - now)

    def retry_after(self, source: str, *, trusted: bool = False) -> float:
        """Seconds the source must still wait, or 0.0 when allowed — the
        greater of the per-source backoff and the ceiling that applies: the
        paired callers' own for a ``trusted`` caller; for anyone else the
        global one, which a network with no failure in the window passes
        within the reserve."""
        now = time.monotonic()
        wait = self._global_retry_after(source, now, trusted)
        entry = self._failures.get(source)
        if entry is not None:
            failures, last = entry
            charged = failures - self.free_attempts
            if charged > 0:
                delay = min(BACKOFF_BASE_SEC * (2 ** (charged - 1)), BACKOFF_CAP_SEC)
                wait = max(wait, (last + delay) - now)
        return max(0.0, wait)

    def _count(self, source: str, trusted: bool = False) -> float:
        now = time.monotonic()
        failures, _ = self._failures.get(source, (0, 0.0))
        self._failures[source] = (failures + 1, now)
        self._net_last[self._network(source)] = now
        (self._paired if trusted else self._global).append(now)
        self._prune_global(now)
        return now

    def _uncount(self, reserved: tuple[float, bool]) -> None:
        stamp, trusted = reserved
        try:
            (self._paired if trusted else self._global).remove(stamp)
        except ValueError:
            pass

    def record_failure(self, source: str) -> None:
        """A confirmed failure. If the attempt was :meth:`reserve`d this
        is a no-op on the counters — the reservation already counted it."""
        self._prior_last.pop(source, None)
        if self._reserved.pop(source, None) is None:
            self._count(source)

    def reserve(self, source: str, *, trusted: bool = False) -> None:
        """Count the attempt BEFORE the expensive verify. The check in
        :meth:`retry_after` and the record used to sit either side of an
        ``await`` (the DB read + argon2), so several attempts from one
        source could all pass the check before any of them was recorded.
        Reserving up front closes that window: the attempt is a failure
        until :meth:`record_success` says otherwise. ``trusted``: a paired
        caller, counted against the paired ceiling, drawing nothing from
        the reserve."""
        now = time.monotonic()
        if not trusted and self._tripped(now) and not self._failed_in_window(source, now):
            self._reserve_used.setdefault(self._network(source), now)
        self._prior_last[source] = self._failures.get(source, (0, 0.0))[1]
        self._reserved[source] = (self._count(source, trusted), trusted)

    def release(self, source: str) -> None:
        """Hand back an outstanding reservation WITHOUT a verdict: the check
        could not run (the database did not answer), so the attempt was
        neither a failure nor a success; or the attempt said nothing about
        the password (a good phone-grant exchange). Undoes what :meth:`reserve` counted,
        and the streak and its wait are left as they were."""
        reserved = self._reserved.pop(source, None)
        prior_last = self._prior_last.pop(source, None)
        if reserved is None:
            return
        self._uncount(reserved)
        entry = self._failures.get(source)
        if entry is not None:
            failures, last = entry
            if failures <= 1:
                self._failures.pop(source, None)
            else:
                self._failures[source] = (
                    failures - 1, last if prior_last is None else prior_last
                )
        self._renet(source)

    def record_success(self, source: str) -> None:
        # Clears the source's OWN streak. A reservation this attempt made
        # was not a failure after all, so it leaves the global window too;
        # earlier CONFIRMED failures from this source stay there — that
        # ceiling is an aggregate-abuse backstop and drains only on its
        # own clock, so a single success can't reset it.
        self._failures.pop(source, None)
        self._prior_last.pop(source, None)
        reserved = self._reserved.pop(source, None)
        if reserved is not None:
            self._uncount(reserved)
        self._renet(source)

    def reset(self) -> None:
        self._net_last.clear()
        self._swept_at = 0.0
        self._failures.clear()
        self._global.clear()
        self._paired.clear()
        self._reserved.clear()
        self._prior_last.clear()
        self._reserve_used.clear()


LOGIN_BACKOFF = LoginBackoff()

# The same machinery, a SEPARATE ledger, for wrong household device
# tokens (:func:`_classify_device`). Separate because the two tiers must
# not throttle each other: a phone left holding a rotated token would
# otherwise push the person's own admin login behind a wait, and a
# guesser on the device tier could lock the admin out of the very page
# that fixes it.
#
# The aggregate ceiling is OFF here, deliberately, and this is the one
# place the two instances differ in posture. The device tier is the
# ORDINARY household surface: an aggregate ceiling means any host that
# can reach the port can put the whole house — every phone, every
# browser, every satellite — behind a 429 by sending rubbish tokens from
# one address. That trade is worth taking for the admin password, which
# is the one credential a slow remote guess could plausibly reach; it is
# not worth taking for a 64-bit phrase whose per-source ladder already
# caps a guesser at roughly 50 tries an hour (three ledgers of 17 each).
# Rotating source addresses does not help an attacker here: a /24 of spoofed
# peers buys ~12000 guesses an hour against 2**64.
DEVICE_TOKEN_BACKOFF = LoginBackoff(
    free_attempts=DEVICE_TOKEN_FREE_ATTEMPTS, global_ceiling=False
)


def device_token_retry_after(conn: Any, *, ledger: str = "") -> float:
    """Seconds this source must wait before another household token of
    its will even be looked at."""
    return DEVICE_TOKEN_BACKOFF.retry_after(ledger + request_source(conn))


def device_token_throttled_error(conn: Any, *, ledger: str = "") -> HTTPException:
    """The 429 a throttled device-tier caller gets, with ``Retry-After``.

    The detail names the usual cause for the person reading it (2026-10-17:
    a phone was locked out by a browser tab on that same phone still
    holding a reinstalled server's household token; the 429 named neither).
    It says nothing an attacker did not know: that this address sent wrong
    tokens is what the 429 already means, and the advice is the same for
    every caller. Same status, same tiers, same ``Retry-After``; it still
    names the header and keeps "retry in Ns", which the dashboard reads
    when a cross-origin page cannot see ``Retry-After``."""
    wait = device_token_retry_after(conn, ledger=ledger)
    return HTTPException(
        status_code=429,
        detail=(
            f"too many wrong {DEVICE_TOKEN_HEADER} values from this address — "
            f"retry in {wait:.0f}s. A device or browser tab at this address may "
            "still be sending an old household token (after a reinstall or a "
            "token change): pair it again or close it, or sign in as an admin"
        ),
        headers={"Retry-After": str(max(1, int(wait + 0.999)))},
    )


def enforce_login_backoff(request: Request, *, trusted: bool = False) -> str:
    """Raise 429 (with Retry-After) while the source is throttled;
    otherwise RESERVE the attempt (it counts as a failure from this
    moment, before any ``await`` or argon2 work) and return the source
    key. The caller reports the outcome with ``LOGIN_BACKOFF.record_success``
    (releases the reservation) or ``record_failure`` (confirms it).
    ``trusted``: the request comes from a paired browser
    (:func:`login_caller_is_paired`): it is counted against the paired
    callers' own ceiling, never the global one unpaired hosts fill
    (R7-ROUTE-12); its own per-source ladder still holds it."""
    source = request_source(request)
    wait = LOGIN_BACKOFF.retry_after(source, trusted=trusted)
    if wait > 0:
        raise HTTPException(
            status_code=429,
            detail=f"too many failed attempts — retry in {wait:.0f}s",
            headers={"Retry-After": str(max(1, int(wait + 0.999)))},
        )
    LOGIN_BACKOFF.reserve(source, trusted=trusted)
    return source


async def login_caller_is_paired(request: Request) -> bool:
    """Whether a sign-in attempt comes from a paired browser or phone: it
    presents the household token (``X-Device-Token``) or a live admin
    cookie. Such a caller is held by the paired callers' own ceiling
    (:data:`GLOBAL_LOGIN_PAIRED_MAX_FAILURES`), not the global one
    (R7-ROUTE-12), so a LAN host spraying wrong passwords from many
    addresses can't keep the house's own devices from signing in. A check
    that can't run reads as no (the ceiling applies)."""
    try:
        if await check_device_request(request) in ("ok", "admin"):
            return True
        return await check_admin_request(request) in ("ok", "cookie-only")
    except Exception:  # noqa: BLE001 — can't tell: the ceiling applies
        return False


# ─── Outbound-fetch rate limit (in-memory, §7.3 / §4.8) ───────────────────


class SlidingWindowLimiter:
    """Per-source request budget in a sliding window. Guards the
    outbound-fetch tier (server fetches a caller-chosen URL) for callers
    WITHOUT an admin session."""

    def __init__(
        self,
        max_per_window: int = URL_FETCH_MAX_PER_WINDOW,
        window_sec: float = URL_FETCH_WINDOW_SEC,
    ) -> None:
        self.max_per_window = max_per_window
        self.window_sec = window_sec
        self._hits: dict[str, list[float]] = {}

    def has_room(self, source: str) -> bool:
        """Whether one more request from ``source`` would be allowed now,
        without counting it (for a check made against two limits, so a
        refusal by one spends nothing of the other)."""
        now = time.monotonic()
        hits = [t for t in self._hits.get(source, []) if now - t < self.window_sec]
        return len(hits) < self.max_per_window

    def allow(self, source: str) -> bool:
        return self.reserve(source) is not None

    def reserve(self, source: str) -> float | None:
        """Count one request from ``source`` now if there is room, and
        return its stamp (``None``: no room, nothing counted). Synchronous,
        so on one event loop no two callers can both take the last place;
        :meth:`release` gives the place back when the request came to
        nothing."""
        now = time.monotonic()
        hits = [t for t in self._hits.get(source, []) if now - t < self.window_sec]
        if len(hits) >= self.max_per_window:
            self._hits[source] = hits
            return None
        hits.append(now)
        self._hits[source] = hits
        return now

    def release(self, source: str, stamp: float) -> None:
        """Take back the request :meth:`reserve` counted at ``stamp``."""
        hits = self._hits.get(source)
        if hits and stamp in hits:
            hits.remove(stamp)

    def reset(self) -> None:
        self._hits.clear()


URL_FETCH_LIMITER = SlidingWindowLimiter()


@dataclass(frozen=True)
class OutboundFetchDecision:
    allowed: bool
    status: int = 200
    detail: str = ""
    # True when an admin session let it through (no per-source limits).
    admin: bool = False


async def check_outbound_fetch(
    request: Request, url: str, *, url_allowed_by_fulfillers
) -> OutboundFetchDecision:
    """The §7.3 outbound-fetch tier for add-by-url style endpoints:
    an admin session passes outright; otherwise the URL must satisfy a
    registered fulfiller's ``url_matcher`` allowlist AND the per-source
    rate limit. ``url_allowed_by_fulfillers`` is injected (a callable
    ``str -> bool``) so this module stays importable by the web process
    without dragging in the core acquisition service."""
    result = await check_admin_request(request)
    if result == "ok":
        return OutboundFetchDecision(True, admin=True)
    source = request_source(request)
    if not URL_FETCH_LIMITER.allow(source):
        return OutboundFetchDecision(
            False, 429, "Too many links at once. Try again in a minute."
        )
    try:
        matched = bool(url_allowed_by_fulfillers(url))
    except Exception as e:  # pragma: no cover — matcher bug
        log.warning("fulfiller url matcher raised: %s", e)
        matched = False
    if matched:
        return OutboundFetchDecision(True)
    return OutboundFetchDecision(
        False,
        403,
        (
            "This link can't be added here. No installed plugin handles "
            "it, and only an admin can add other links, on the dashboard."
        ),
    )


# ─── Guests on a playing room's queue (owner decision 2026-10-10) ─────────
#
# "Guests should be able to edit queues that rooms are actively playing."
# A phone or browser holding NO household credential — a friend on the
# Wi-Fi — may read a room's queue and add to it, remove from it and
# reorder it, and pause / resume / skip / go back, but only while that room
# is playing (MPD ``play`` or ``pause`` with a current song), and until an
# admin bans that guest (``domovoi/guest_bans.py``). No clear or stop
# route, never an idle room, never the song that is playing now. This
# deliberately loosens the device tier the October security round put on
# the room queue and the transport controls, and only there; the household
# switch is ``Settings.guest_queue_editing`` (default on).
#
# This is the SHARED half, used by both hops: who counts as a guest, the
# per-source throttle on a guest's actions, and the headers that say which
# guest it is. Whether the room is playing is the core's call alone
# (``domovoi/guest_queue.py``) because only the core can see MPD; the web
# hop passes a guest through to it and never lends it a credential.

# A guest's actions (queue edits and transport) per source address within
# the window. A person tapping "move up" a dozen times is nowhere near it;
# a script on the Wi-Fi hammering a room's MPD is.
GUEST_QUEUE_WINDOW_SEC = 60.0
GUEST_QUEUE_MAX_PER_WINDOW = 30
GUEST_QUEUE_LIMITER = SlidingWindowLimiter(
    max_per_window=GUEST_QUEUE_MAX_PER_WINDOW, window_sec=GUEST_QUEUE_WINDOW_SEC
)

# A guest's queue READS, on a bucket of their own: larger, because the
# dashboard re-reads on every now-playing change and every 15 s, but there,
# because each read is an MPD status / currentsong / playlist look.
GUEST_READ_WINDOW_SEC = 60.0
GUEST_READ_MAX_PER_WINDOW = 120
GUEST_READ_LIMITER = SlidingWindowLimiter(
    max_per_window=GUEST_READ_MAX_PER_WINDOW, window_sec=GUEST_READ_WINDOW_SEC
)

# The header a guest's request must carry (review finding 1, 2026-10-11).
# A page on any web site can make a browser on the LAN send a "simple"
# cross-site POST — no custom header, so no CORS preflight — and a guest
# needs no credential, so without this a skip could ride on any page the
# household opens. A custom header forces the preflight a foreign origin
# fails. The dashboard sends X-Requested-With (WEB-6) and its device id on
# every call, the web hop forwards both, the kiosk sends X-Requested-With.
GUEST_SAME_SITE_HEADERS = ("x-requested-with", "x-domovoi-device-id")
GUEST_CROSS_SITE_DETAIL = (
    "a guest's request has to come from the dashboard (X-Requested-With) — "
    "a request another site's page made this browser send is refused"
)

# What a guest is told when the room is not playing. It names the device
# token on purpose: the dashboard opens its "pair this browser" prompt for
# a refusal that does, which is the way to change an idle room. The web
# hop recognises this exact sentence to answer the queue READ quietly
# instead (``web/backend/api/music_queue.py``), so it lives here, where
# both processes read it.
GUEST_ROOM_IDLE_DETAIL = (
    "that room isn't playing, so a guest can't use its queue — pair this "
    "phone with the household device token, or sign in as an admin"
)

# A guest removing the song that is playing now would be a skip by the back
# door; a guest who wants the next song has the skip button (refused at
# the core, which knows which entry is playing).
GUEST_PLAYING_ENTRY_DETAIL = (
    "a guest can't remove the song that's playing now — skip it instead, "
    "or pair this phone with the household device token"
)

# What a guest an admin banned is told (``domovoi/guest_bans.py``). It
# names the device token for the same reason as the idle sentence.
GUEST_BANNED_DETAIL = (
    "an admin has stopped guests on this phone from changing the music — "
    "pair it with the household device token, or ask the admin"
)

# The guest's self-asserted device id, on every dashboard request and on
# the web→core hop. Self-asserted like the body's ``device_id``: it is
# what a guest ban and the guests-seen list match on, never a credential.
GUEST_DEVICE_HEADER = "X-Domovoi-Device-Id"

# The caller's User-Agent as the web hop received it. The hop's own client
# sends its own, so the original rides here, and — like X-Forwarded-For —
# is believed only from a peer in TRUSTED_PROXIES.
FORWARDED_UA_HEADER = "X-Forwarded-User-Agent"


def guest_device_id(request: Any) -> str | None:
    """The device id a guest says it is, from :data:`GUEST_DEVICE_HEADER`."""
    value = (request.headers.get(GUEST_DEVICE_HEADER.lower()) or "").strip()
    return value or None


def request_user_agent(request: Any) -> str | None:
    """The caller's user agent: the web hop's forwarded one when the peer
    is a trusted proxy (the same rule as :func:`request_source`), else the
    request's own."""
    peer = request.client.host if getattr(request, "client", None) else "unknown"
    hop = (getattr(request, "scope", None) or {}).get(web_hop.SCOPE_KEY)
    if hop or proxy_trusted(peer):
        forwarded = (request.headers.get(FORWARDED_UA_HEADER.lower()) or "").strip()
        if forwarded:
            return forwarded
    return (request.headers.get("user-agent") or "").strip() or None


def presents_household_credential(request: Any, *, read: bool = False) -> bool:
    """True when the request carries ANY credential the device tier reads:
    ``X-Device-Token``, an ``Authorization`` Bearer, the dashboard cookie,
    or — on a read only — ``?device_token=``. Valid or not: a caller that
    presents one is judged on it exactly as before the guest rule, so a
    stale token is still a 401 (and still charged), never a guest."""
    if device_token_from_request(request) or bearer_token(request) or cookie_token(request):
        return True
    if read:
        return bool((request.query_params.get(DEVICE_TOKEN_QUERY) or "").strip())
    return False


async def check_queue_guest(
    request: Any, *, read: bool, guests_allowed: bool
) -> bool:
    """Classify a caller of a room-queue route. Returns False for a
    HOUSEHOLD caller — it passed :func:`require_device` (or, for a read,
    :func:`require_device_read`), or the pre-setup grace applies: exactly
    the gate these routes wore before — and True for a GUEST: no credential
    at all, after setup, with the household switch on.

    Anything else gets the device tier's own refusal, unchanged: a stale
    token, a cookie-only write, a throttled source, and a guest while
    ``guests_allowed`` is False (the switch off is today's behaviour, to
    the word). Which room, and whether it is playing, is not decided here:
    the caller does that (the core with MPD in hand; the web hop never
    can, so it passes the guest through)."""
    if presents_household_credential(request, read=read):
        if read:
            await require_device_read(request)
        else:
            await require_device(request)
        return False
    result = await check_admin_request(request)
    if result == "pre-setup":
        return False
    if result == "no-auth" and guests_allowed:
        return True
    # "no-auth" with the switch off, or "invalid" (the DB did not answer):
    # what require_device says to a request carrying nothing.
    raise HTTPException(
        status_code=401,
        detail=f"{DEVICE_TOKEN_HEADER} or admin session required",
    )


async def request_is_guest(request: Any) -> bool:
    """Whether ``request`` comes from a GUEST, for an answer's wording only
    ("who lives here?", "who's the owner?": domovoi/house_facts.py,
    domovoi/owner_easter_eggs.py). The same rule as
    :func:`check_queue_guest`: after setup, a caller presenting NO
    household credential at all (no device token, no Bearer, no dashboard
    cookie). Anyone presenting one is the household's (a bad one is
    refused by its route's own gate first); before setup everyone on the
    LAN is (the pre-setup grace). A check that can't run is a guest: the
    answers it words hold back the household's names, so they fail
    closed. It authorizes nothing.

    The chat's routes are household-only (``require_device``), so there
    this is False unless that gate ever lets a guest in."""
    if request is None:
        return False
    if presents_household_credential(request):
        return False
    try:
        return await check_admin_request(request) == "no-auth"
    except Exception:  # noqa: BLE001 — can't tell: hold the names back
        return True


def assert_guest_same_site(request: Any) -> None:
    """403 for a guest request carrying none of
    :data:`GUEST_SAME_SITE_HEADERS` — what a cross-site "simple" request
    looks like. A household caller's request is never asked: its
    credential header already forces the preflight."""
    if any((request.headers.get(h) or "").strip() for h in GUEST_SAME_SITE_HEADERS):
        return
    raise HTTPException(status_code=403, detail=GUEST_CROSS_SITE_DETAIL)


def charge_guest_queue_read(request: Any) -> None:
    """Spend one of this source's guest queue reads, or raise 429."""
    if GUEST_READ_LIMITER.allow(request_source(request)):
        return
    raise HTTPException(
        status_code=429,
        detail="too many queue reads from this address — wait a minute and try again",
        headers={"Retry-After": str(int(GUEST_READ_WINDOW_SEC))},
    )


def charge_guest_queue_edit(request: Any) -> None:
    """Spend one of this source's guest actions, or raise 429 with a
    ``Retry-After``. Keyed on :func:`request_source`, so a dashboard
    guest behind the web hop is counted by its own address on the core
    (loopback's ``X-Forwarded-For`` is trusted) rather than lumped in
    with every other caller of the web process."""
    if GUEST_QUEUE_LIMITER.allow(request_source(request)):
        return
    raise HTTPException(
        status_code=429,
        detail=(
            "too many changes to the music from this address — wait a minute "
            "and try again"
        ),
        headers={"Retry-After": str(int(GUEST_QUEUE_WINDOW_SEC))},
    )
