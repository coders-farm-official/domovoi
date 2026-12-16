"""Signed away chat enrolment (design note AWAY-ENROLL-SIGNING; security
review round 7, R7-TOR-1 / R7-AWAY-1).

Pinned: the fixed test vector both phone apps check their encoders
against (domovoi/tests/data/away_enroll_vector.json), the canonical bytes
and contexts, the enrolment answer's ``signed`` (verifies with the identity
key the health route proves, echoes exactly the keys the house stored,
also after a key replacement, carries the phone's challenge), the status
re-check (signs what the house holds NOW; no ``signed`` when not
enrolled), the seed never leaving the house, the line admins see for each
enrolment and replacement, and a web process that can't read the key
signing nothing (and enrolling nothing).
"""

from __future__ import annotations

import base64
import json
import secrets
from pathlib import Path
from types import SimpleNamespace

import pytest

from domovoi import server_identity as si
from domovoi.away import keys as away_keys
from domovoi.away import store as away_store
from domovoi.db.session import session_scope
from domovoi.friend_houses import service as svc
from domovoi.friend_houses.noise import public_bytes
from domovoi.tests.auth_testkit import _db, core_client, web_client  # noqa: F401 — fixture
from domovoi.tests.away_kit import away_db, b64url, claimed, enroll, house_identity, phone, tor_auth_pub  # noqa: F401
from domovoi.tests.conftest import requires_db
from web.backend.api import away as away_api

VECTOR = Path(__file__).parent / "data" / "away_enroll_vector.json"


def _vector() -> dict:
    return json.loads(VECTOR.read_text(encoding="utf-8"))


# ─── the test vector and the canonical bytes (DB-free) ───────────────────


def test_the_code_reproduces_the_test_vector() -> None:
    v = _vector()
    seed = bytes.fromhex(v["seed_hex"])
    ident = si.ServerIdentity(seed=seed, public=si.public_key_for(seed))
    assert ident.public_key_b64 == v["public_key"]
    for case, kind, context in ((v, si.AWAY_ENROLL_KIND, si.AWAY_ENROLL_CONTEXT),
                                (v["status"], si.AWAY_STATUS_KIND, si.AWAY_STATUS_CONTEXT)):
        doc = case["doc"]
        assert doc["kind"] == kind and case["context"].encode("ascii") == context
        fields = {k: val for k, val in doc.items() if k != "kind"}
        assert si.away_doc(kind, **fields) == doc
        message = si.away_message(doc)
        assert message.hex() == case["signed_bytes_hex"]
        assert message == context + b"\n" + si.canonical_json(doc)
        signed = ident.signed_away(doc)
        assert signed == {"algorithm": "ed25519", "public_key": v["public_key"], "doc": doc,
                          "signature": case["signature"]}
        assert si.verify(ident.public, message, base64.b64decode(case["signature"]))


def test_the_vector_doc_is_the_contracts_shape() -> None:
    doc = _vector()["doc"]
    assert list(doc) == ["kind", "device_id", "noise_pub", "tor_auth_pub", "onion", "port",
                         "house_noise_pub", "proto", "issued_at"]
    assert len(doc["noise_pub"]) == 43 and "=" not in doc["noise_pub"]
    assert len(doc["tor_auth_pub"]) == 52 and doc["tor_auth_pub"] == doc["tor_auth_pub"].upper()
    assert len(doc["house_noise_pub"]) == 43 and len(doc["onion"]) == 62
    assert all(type(doc[k]) is int for k in ("port", "proto", "issued_at"))
    assert all(isinstance(v, str) and v.isascii() for k, v in doc.items() if k not in ("port", "proto", "issued_at"))


def test_canonical_bytes_are_stable_whatever_the_key_order() -> None:
    doc = _vector()["doc"]
    shuffled = dict(reversed(list(doc.items())))
    assert si.away_message(shuffled) == si.away_message(doc)
    raw = si.away_message(doc)[len(si.AWAY_ENROLL_CONTEXT) + 1:]
    assert b" " not in raw and raw.startswith(b'{"device_id":')
    assert si.away_message({**doc, "kind": si.AWAY_STATUS_KIND}).startswith(b"domovoi-away-status-v1\n")


def test_the_two_contexts_never_stand_in_for_each_other_or_anything_else() -> None:
    contexts = {si.AWAY_ENROLL_CONTEXT, si.AWAY_STATUS_CONTEXT, si.HEALTH_CONTEXT, si.MANIFEST_CONTEXT,
                si.MANIFEST_CONTEXT_V2, si.SUPPORT_CONTEXT}
    assert len(contexts) == 6
    assert (si.AWAY_ENROLL_CONTEXT, si.AWAY_STATUS_CONTEXT) == (b"domovoi-away-enroll-v1", b"domovoi-away-status-v1")
    v = _vector()
    seed = bytes.fromhex(v["seed_hex"])
    public = si.public_key_for(seed)
    sig = base64.b64decode(v["signature"])
    as_status = si.away_message({**v["doc"], "kind": si.AWAY_STATUS_KIND})
    assert not si.verify(public, as_status, sig)
    with pytest.raises(ValueError):
        si.away_message({**v["doc"], "kind": "support_open"})


def test_a_challenge_is_carried_only_when_given() -> None:
    fields = {k: val for k, val in _vector()["doc"].items() if k != "kind"}
    assert "challenge" not in si.away_doc(si.AWAY_ENROLL_KIND, **fields)
    assert si.away_doc(si.AWAY_ENROLL_KIND, challenge="abc", **fields)["challenge"] == "abc"


def test_the_seed_never_shows_in_a_repr() -> None:
    seed = bytes.fromhex(_vector()["seed_hex"])
    ident = si.ServerIdentity(seed=seed, public=si.public_key_for(seed))
    text = repr(ident) + str(ident)
    assert repr(seed) not in text and seed.hex() not in text and "seed" not in text
    assert repr(ident.public) in text                                   # the public half still shows


def test_the_web_never_creates_an_identity(tmp_path) -> None:
    path = tmp_path / "server-identity.json"
    assert si.load_existing(path) is None and not path.exists()
    made = si.load_or_create(path)
    assert si.load_existing(path) == made


# ─── the routes (test database) ──────────────────────────────────────────


@pytest.fixture
def told(monkeypatch):
    async def tell(_request):
        return True

    async def state(_device):
        return "ready", None

    monkeypatch.setattr(away_api, "tell_core", tell)
    monkeypatch.setattr(away_api, "core_state", state)
    monkeypatch.setitem(away_api._CORE, "heard", True)  # a core that has answered (R8-DAC2-1 web)
    monkeypatch.setattr(svc, "sys", SimpleNamespace(platform="linux"))


def _verify(signed: dict) -> dict:
    """The app's checks 1 and 2: the key, then the signature. Returns the doc."""
    assert signed["algorithm"] == "ed25519"
    public = base64.b64decode(signed["public_key"])
    assert si.verify(public, si.away_message(signed["doc"]), base64.b64decode(signed["signature"]))
    return signed["doc"]


@requires_db
@pytest.mark.asyncio
async def test_the_enrolment_answer_is_signed_by_the_key_health_proves(away_db, told) -> None:
    async with web_client() as c, core_client() as core:
        base, _, _ = await claimed(c)
        p = await phone(c, base)
        out = await enroll(c, p)
        doc = _verify(out["signed"])
        # The same key the core proves on /v1/health?challenge (what
        # /api/health passes through, and what the apps pinned at pairing).
        challenge = secrets.token_hex(16)
        health = (await core.get(f"/v1/health?challenge={challenge}")).json()["identity"]
        assert out["signed"]["public_key"] == health["public_key"] == house_identity().public_key_b64
        assert si.verify(base64.b64decode(health["public_key"]), si.health_message(challenge),
                         base64.b64decode(health["signature"]))
        # Check 3: the phone's own keys and device id; check 4: the top-level fields.
        assert doc["kind"] == "away_enroll" and doc["device_id"] == p["id"]
        assert (doc["noise_pub"], doc["tor_auth_pub"]) == (p["body"]["noise_pub"], p["body"]["tor_auth_pub"])
        assert {k: doc[k] for k in ("onion", "port", "house_noise_pub", "proto")} == {
            k: out[k] for k in ("onion", "port", "house_noise_pub", "proto")}
        assert type(doc["issued_at"]) is int and "challenge" not in doc


@requires_db
@pytest.mark.asyncio
async def test_the_doc_echoes_exactly_the_stored_keys_also_after_a_replacement(away_db, told) -> None:
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    async with web_client() as c:
        base, admin, _ = await claimed(c)
        p = await phone(c, base)
        first = _verify((await enroll(c, p))["signed"])
        async with session_scope() as s:
            tor, noise = await away_store.stored_keys(s, p["id"])
        assert (first["tor_auth_pub"], first["noise_pub"]) == (tor, away_keys.b64url(noise))
        # Someone on the home network replays the phone's credentials with
        # keys of its own: the answer says so (the real phone sees keys
        # that aren't its own), and the household sees a second line.
        p["body"] = {"tor_auth_pub": tor_auth_pub(), "noise_pub": b64url(public_bytes(X25519PrivateKey.generate()))}
        second = _verify((await enroll(c, p))["signed"])
        async with session_scope() as s:
            tor2, noise2 = await away_store.stored_keys(s, p["id"])
        assert (second["tor_auth_pub"], second["noise_pub"]) == (tor2, away_keys.b64url(noise2))
        assert (second["tor_auth_pub"], second["noise_pub"]) == (p["body"]["tor_auth_pub"], p["body"]["noise_pub"])
        assert second["noise_pub"] != first["noise_pub"]
        listing = (await c.get("/api/away/phones", headers=admin)).json()
        assert [(line["device_id"], line["kind"]) for line in listing["log"]] == [
            (p["id"], "set_up_again"), (p["id"], "enrolled")]                     # newest first
        assert all(line["name"] and line["at"] for line in listing["log"])
        (row,) = listing["phones"]
        assert row["last_enrolled_at"] == listing["log"][0]["at"] >= row["enrolled_at"]


@requires_db
@pytest.mark.asyncio
async def test_status_signs_what_the_house_holds_now(away_db, told) -> None:
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    async with web_client() as c:
        base, _, _ = await claimed(c)
        p = await phone(c, base)
        r = await c.get("/api/away/status", headers=p["headers"])
        assert r.status_code == 200 and r.json()["enrolled"] is False and "signed" not in r.json()
        out = await enroll(c, p)
        challenge = secrets.token_hex(16)
        r = await c.get(f"/api/away/status?challenge={challenge}", headers=p["headers"])
        doc = _verify(r.json()["signed"])
        assert doc["kind"] == "away_status" and doc["challenge"] == challenge
        assert (doc["device_id"], doc["noise_pub"], doc["tor_auth_pub"]) == (
            p["id"], p["body"]["noise_pub"], p["body"]["tor_auth_pub"])
        assert {k: doc[k] for k in ("onion", "port", "house_noise_pub", "proto")} == {
            k: out[k] for k in ("onion", "port", "house_noise_pub", "proto")}
        # An impostor's keys replace the phone's: the next status shows them.
        impostor = {"tor_auth_pub": tor_auth_pub(), "noise_pub": b64url(public_bytes(X25519PrivateKey.generate()))}
        r = await c.post("/api/away/enroll", json=impostor, headers=p["headers"])
        assert r.status_code == 200
        doc = _verify((await c.get("/api/away/status", headers=p["headers"])).json()["signed"])
        assert (doc["noise_pub"], doc["tor_auth_pub"]) == (impostor["noise_pub"], impostor["tor_auth_pub"])
        assert "challenge" not in doc
        # Turned off: unsigned again.
        assert (await c.request("DELETE", "/api/away/enroll", headers=p["headers"])).status_code == 200
        r = await c.get("/api/away/status", headers=p["headers"])
        assert r.json()["enrolled"] is False and "signed" not in r.json()


@requires_db
@pytest.mark.asyncio
async def test_a_challenge_with_unsignable_characters_is_refused(away_db, told) -> None:
    async with web_client() as c:
        base, _, _ = await claimed(c)
        p = await phone(c, base)
        r = await c.post("/api/away/enroll", json={**p["body"], "challenge": "a\nb"}, headers=p["headers"])
        assert (r.status_code, r.json()["code"]) == (400, "bad_challenge")
        r = await c.post("/api/away/enroll", json={**p["body"], "challenge": 7}, headers=p["headers"])
        assert (r.status_code, r.json()["code"]) == (400, "bad_challenge")
        async with session_scope() as s:
            assert await away_store.stored_keys(s, p["id"], current=False) is None   # nothing stored
        r = await c.get("/api/away/status?challenge=a%20b", headers=p["headers"])
        assert (r.status_code, r.json()["code"]) == (400, "bad_challenge")
        out = await c.post("/api/away/enroll", json={**p["body"], "challenge": "abc-123"}, headers=p["headers"])
        assert _verify(out.json()["signed"])["challenge"] == "abc-123"


@requires_db
@pytest.mark.asyncio
async def test_the_seed_never_appears_in_any_answer(away_db, told) -> None:
    ident = house_identity()
    secrets_seen = {ident.seed.hex(), si.b64(ident.seed), base64.urlsafe_b64encode(ident.seed).decode().rstrip("=")}
    async with web_client() as c:
        base, admin, _ = await claimed(c)
        p = await phone(c, base)
        bodies = [(await c.post("/api/away/enroll", json=p["body"], headers=p["headers"])).text,
                  (await c.get("/api/away/status", headers=p["headers"])).text,
                  (await c.get("/api/away/phones", headers=admin)).text]
    for body in bodies:
        assert not any(s in body for s in secrets_seen)


@requires_db
@pytest.mark.asyncio
async def test_no_readable_identity_enrols_nothing(away_db, told, monkeypatch) -> None:
    monkeypatch.setattr(si, "load_existing", lambda path=None: None)
    async with web_client() as c:
        base, admin, _ = await claimed(c)
        p = await phone(c, base)
        r = await c.post("/api/away/enroll", json=p["body"], headers=p["headers"])
        assert (r.status_code, r.json()["code"]) == (503, "identity_unavailable")
        async with session_scope() as s:
            assert await away_store.stored_keys(s, p["id"], current=False) is None
        assert (await c.get("/api/away/phones", headers=admin)).json()["log"] == []


@requires_db
@pytest.mark.asyncio
async def test_a_house_still_starting_signs_no_v1_document(away_db, told, monkeypatch) -> None:
    """R8-DAC2-1: while the house can speak DAC2 but isn't ready, enrolling
    says "starting" (nothing stored) and a status answer carries no
    signature, so a phone never reads a v1 document as "can't"."""
    async with web_client() as c:
        base, _, _ = await claimed(c)
        p = await phone(c, base)
        out = await enroll(c, p)  # ready house: signed, as before
        assert out["signed"]["doc"]["kind"] == "away_enroll"
        monkeypatch.setitem(away_api._CORE, "pq_pending", True)
        r = await c.get("/api/away/status", headers=p["headers"])
        assert r.json()["enrolled"] is True and "signed" not in r.json()
        r = await c.post("/api/away/enroll", json=p["body"], headers=p["headers"])
        assert r.status_code == 503 and r.json()["code"] == "starting"
        monkeypatch.setitem(away_api._CORE, "pq_pending", False)
        assert "signed" in (await c.get("/api/away/status", headers=p["headers"])).json()


def _first_phone_core(monkeypatch, *, settles: bool):
    """A core that says "pending, idle" before the first phone is enrolled
    (nothing runs the listener yet), and after the web told it: still
    pending once, then ready (``settles``) or pending for good."""
    calls = {"n": 0, "told": 0}
    for key in ("pq", "pq_pending", "pq_idle", "heard"):  # put back after the test
        monkeypatch.setitem(away_api._CORE, key, away_api._CORE[key])

    async def tell(_request):
        calls["told"] += 1
        return True

    async def state(_device):
        calls["n"] += 1
        away_api._CORE["heard"] = True
        if calls["told"] == 0:
            away_api._CORE.update(pq=False, pq_pending=True, pq_idle=True)
        elif settles and calls["n"] >= 3:
            away_api._CORE.update(pq=True, pq_pending=False, pq_idle=False)
        else:
            away_api._CORE.update(pq=False, pq_pending=True, pq_idle=False)
        return "starting", None

    async def quick(_seconds):
        return None

    monkeypatch.setattr(away_api, "tell_core", tell)
    monkeypatch.setattr(away_api, "core_state", state)
    monkeypatch.setattr(away_api.asyncio, "sleep", quick)
    monkeypatch.setattr(away_api, "PQ_FIRST_WAIT_SEC", 0.05 if not settles else 30.0)
    monkeypatch.setattr(si, "pq_id_commitment", lambda *_a, **_k: "Y29tbWl0")
    return calls


@pytest.mark.asyncio
async def test_the_first_phone_is_answered_with_a_v2_document_once_the_house_speaks_dac2(away_db, monkeypatch) -> None:
    """R8M-HANDSHAKES-5: no listener runs before the first enrolment, so the
    answer waits for it and is signed for what the house speaks."""
    _first_phone_core(monkeypatch, settles=True)
    async with web_client() as c:
        base, _, _ = await claimed(c)
        p = await phone(c, base)
        out = await enroll(c, p)
        assert out["proto"] == 2 and out["signed"]["doc"]["proto"] == 2


@pytest.mark.asyncio
async def test_a_set_up_again_answered_503_leaves_the_earlier_keys_as_they_were(away_db, monkeypatch) -> None:
    """Security, round 8f: "nothing was set up" must be true for a phone that
    had keys already: the row (keys and time) is put back exactly."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    from sqlalchemy import text

    _first_phone_core(monkeypatch, settles=True)
    async with web_client() as c:
        base, _, _ = await claimed(c)
        p = await phone(c, base)
        await enroll(c, p)
        async with session_scope() as s:
            before = dict((await s.execute(text("SELECT * FROM away_phones WHERE device_id = :d"),
                                           {"d": p["id"]})).mappings().one())
        _first_phone_core(monkeypatch, settles=False)
        p["body"] = {**p["body"], "tor_auth_pub": tor_auth_pub(),
                     "noise_pub": b64url(public_bytes(X25519PrivateKey.generate()))}
        r = await c.post("/api/away/enroll", json=p["body"], headers=p["headers"])
        assert r.status_code == 503 and r.json()["code"] == "starting"
        async with session_scope() as s:
            after = dict((await s.execute(text("SELECT * FROM away_phones WHERE device_id = :d"),
                                          {"d": p["id"]})).mappings().one())
        assert after == before


@pytest.mark.asyncio
async def test_the_first_phone_keeps_nothing_when_the_house_never_says(away_db, monkeypatch) -> None:
    _first_phone_core(monkeypatch, settles=False)
    async with web_client() as c:
        base, _, _ = await claimed(c)
        p = await phone(c, base)
        r = await c.post("/api/away/enroll", json=p["body"], headers=p["headers"])
        assert r.status_code == 503 and r.json()["code"] == "starting"
        async with session_scope() as s:
            assert await away_store.is_enrolled(s, p["id"]) is False
