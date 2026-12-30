"""Models page API — the LLM/STT model-management surface.

The Models page is a one-stop hub: which model is active in each role
(Q&A / tool-routing / speech-to-text), what's installed on disk, a curated
catalog to browse + install from, live host hardware, and per-model fit
badges. This module backs it.

Where each thing comes from (respecting the two-process split):

  * **Installed / loaded Ollama models** — read straight from the local
    Ollama server (``localhost:11434`` on the same host) via the httpx
    helpers in ``domovoi.clients.ollama``. No domovoi hop needed;
    Ollama is a local service both processes can reach. Local-first: these
    views render whenever Ollama is up (no internet required).
  * **Curated catalog** — a static JSON shipped next to this file. Works
    fully offline; only *pulling* a listed model needs network.
  * **Active model slots** — proxied from the Domovoi server's editable-config
    registry (``/v1/admin/config``) so the values are LIVE (the web process
    holds a separate, stale ``settings`` copy). Switching a slot PATCHes the
    same config path — ``ollama_model``/``ollama_tool_model`` are reapply-tier
    (instant), ``whisper_model`` is restart-tier (badge shown).
  * **Hardware** — proxied from the Domovoi server's ``/v1/admin/hardware``
    (it owns the CUDA context), the denominator for every fit badge.
  * **Pulls** — a long streamed download modeled as a durable background job
    (``model_jobs``) with live progress over the LISTEN/NOTIFY → web
    WebSocket bus, exactly like ``download_jobs``.

The pull task runs in THIS (web) process: Ollama is local, and keeping the
transfer here means the Domovoi server's single-process voice pipeline is never
tied up by a multi-GB download.

Who may read what (R8-MAIN151-7): the installed models (with which are
loaded and the Ollama server's exact version), the pull jobs and the
catalog (which Whisper models this host has cached) are the household's,
``require_device_read``: a stranger on the Wi-Fi learned which models the
house runs, which were warm, and which Ollama advisories might apply. The
role slots, the hardware and "Answers at once" forward the caller's
credentials to the core, which decides (an admin read, a device read and a
device read there). ``GET /ai`` answers its switch to anyone and its detail
to an admin.

Pulling, cancelling and deleting are admin-tier (``Authorization: Bearer``):
a pull writes multi-GB files to the host from a registry named in the
request, and a delete removes a model the household depends on. A model
reference may carry its own registry host (``host/ns/model:tag``); that
host goes through ``domovoi.net_safety`` so a pull can't be pointed at a
service inside the house.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from domovoi import admin_auth, ai_features, ai_memory, egress, llm_endpoint, net_safety, off_switches, whisper_cache
from domovoi import ai_engine_host, ollama_engine
from domovoi.admin_auth import (
    require_admin_mutation,
    require_admin_read,
    require_admin_security,
    require_admin_security_read,
    require_device_read,
)
from domovoi.clients import ollama as ollama_client
from domovoi.config import settings as core_settings
from domovoi.config_schema import EDITABLE_FIELDS
from domovoi.ollama_address import dialled
from web.backend.db import session_scope
from web.backend.domovoi_client import (
    auth_forward_headers,
    bridge_response,
    get_admin,
    post_admin,
)

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/models", tags=["models"])

# Role slot → the Settings field that stores it. The page renders one row
# per role; switching writes the mapped field through the config path.
ROLE_TO_FIELD = {
    "qa": "ollama_model",
    "tool": "ollama_tool_model",
    "vision": "ollama_vision_model",
    "stt": "whisper_model",
}

# Each slot's change tier, from the schema: a cookie-only read of the
# config registry leaves the advanced fields out (CORE-6), so the row can't
# take the tier from the read.
_FIELD_TIERS = {spec.name: spec.tier for spec in EDITABLE_FIELDS}

# The roles the dashboard's own text chat answers with
# (web/backend/api/chat.py): its default model and its model for pictures.
# The chat reads them from THIS process's settings copy, which is loaded
# when the dashboard starts and isn't touched by a config save.
_CHAT_ROLES = ("qa", "vision")

_CATALOG_PATH = Path(__file__).resolve().parent.parent / "model_catalog.json"

# In-flight pull tasks, keyed by model_jobs.id. Process-local — a job whose
# task isn't here (after a web restart mid-pull) is reconciled by the reaper
# note below: on GET /jobs we leave stale 'running' rows as-is; Ollama itself
# resumes/dedups a re-issued pull, so re-clicking install is safe.
_pull_tasks: dict[int, asyncio.Task] = {}
_cancelled: set[int] = set()
# What a pull that was running when the box was switched to "never" says.
PULL_CANCELLED_INTERNET_OFF = "cancelled: internet access was turned off"
PULL_CANCELLED_AI_OFF = "cancelled: AI was turned off"


# The roles another model server (domovoi/llm_endpoint.py) takes over, and
# the settings and request keys that hold its names.
_REMOTE_ROLES = {
    "qa": ("llm_openai_model", "model"),
    "tool": ("llm_openai_tool_model", "tool_model"),
    "vision": ("llm_openai_vision_model", "vision_model"),
}
#: What installing or removing a model says when another server answers.
MODELS_ARE_ELSEWHERE = (
    "Domovoi is using another model server. Add and remove models on that server."
)


# ─── Which server answers ───────────────────────────────────────────────────
#
# The core owns it (/v1/admin/llm-endpoint): admin reads, security-tier
# writes, on the caller's own credentials. The API key passes through on the
# way in and never comes back.


class EndpointBody(BaseModel):
    kind: str | None = Field(default=None, max_length=20)
    url: str | None = Field(default=None, max_length=1000)
    api_key: str | None = Field(default=None, max_length=1000)
    model: str | None = Field(default=None, max_length=200)
    tool_model: str | None = Field(default=None, max_length=200)
    vision_model: str | None = Field(default=None, max_length=200)
    confirm: list[str] = Field(default_factory=list, max_length=8)


@router.get("/endpoint", dependencies=[Depends(require_admin_security_read)])
async def get_endpoint(request: Request):
    return bridge_response(
        *await get_admin("/v1/admin/llm-endpoint", headers=auth_forward_headers(request))
    )


@router.post("/ai-engine/update", dependencies=[Depends(require_admin_security)])
async def update_ai_engine(request: Request):
    """The AI engine card's "Update" button: the core starts this server's own
    update of its Ollama. The request carries nothing. Proxy of the core's
    ``POST /v1/admin/ai-engine/update``: ``{ok, error, in_progress}``."""
    return bridge_response(
        *await post_admin("/v1/admin/ai-engine/update", {}, headers=auth_forward_headers(request))
    )


@router.post("/endpoint/test", dependencies=[Depends(require_admin_security)])
async def test_endpoint(body: EndpointBody, request: Request):
    return bridge_response(
        *await post_admin("/v1/admin/llm-endpoint/test", body.model_dump(exclude_none=True),
                          headers=auth_forward_headers(request))
    )


@router.post("/endpoint", dependencies=[Depends(require_admin_security)])
async def set_endpoint(body: EndpointBody, request: Request):
    return bridge_response(
        *await post_admin("/v1/admin/llm-endpoint", body.model_dump(exclude_none=True),
                          headers=auth_forward_headers(request))
    )


# ─── Catalog ────────────────────────────────────────────────────────────────


def _load_catalog() -> dict[str, Any]:
    try:
        return json.loads(_CATALOG_PATH.read_text(encoding="utf-8"))
    except Exception as e:  # pragma: no cover — shipped file should always parse
        log.warning("model catalog load failed: %s", e)
        return {"version": 0, "ollama": [], "whisper": []}


# A household read: the catalog itself is the static file, but each
# Whisper row says whether THIS host has the model cached (R8-MAIN151-7).
@router.get("/catalog", dependencies=[Depends(require_device_read)])
async def get_catalog() -> dict[str, Any]:
    """The curated model catalog (static JSON). Works offline — powers the
    browse-and-install cards, the STT list, and every fit badge's VRAM
    estimate. Each Whisper row carries ``cached``: whether that model is
    already in this host's Hugging Face cache (None when unknown), so the
    page can grey a size that can't load while the box is set to stay off
    the internet."""
    catalog = _load_catalog()
    for row in catalog.get("whisper") or []:
        if isinstance(row, dict):
            try:
                row["cached"] = whisper_cache.whisper_model_cached(str(row.get("name") or ""))
            except Exception:  # noqa: BLE001 — a hint, never a failure
                row["cached"] = None
    return catalog


# ─── Installed / loaded ──────────────────────────────────────────────────────


# A household read (R8-MAIN151-7): every model, which are loaded now, and
# the Ollama server's exact version, which says which advisories apply.
@router.get("/installed", dependencies=[Depends(require_device_read)])
async def get_installed() -> dict[str, Any]:
    """Installed-on-disk Ollama models (``/api/tags``) joined with which are
    loaded in VRAM right now (``/api/ps``). ``ollama_reachable`` is false when
    the local Ollama server is down — the page then shows an offline notice
    instead of an empty 'no models' state (they're different situations).

    ``ollama_version``: the configured Ollama's version against the oldest
    Domovoi runs on (``ollama_client.server_version``): ``{version, ok, min}``,
    ``ok`` False when it is older, None when it can't be told. The page says
    so in words, for an Ollama the household brings itself.

    With another model server (``kind: "openai"``) the list is that
    server's: names only, nothing loaded, no version.

    ``ai_engine`` (null with another model server): ``{ships, remote,
    installs, phase, reason, on_hand, host_side}``, the Ollama release this Domovoi
    checked, whether the configured one is on another computer, and where an
    update of it stands
    (``domovoi.ollama_engine``)."""
    if llm_endpoint.active():
        rows = await ollama_client.tags_or_none()
        return {
            "kind": llm_endpoint.OPENAI,
            "ollama_reachable": rows is not None,
            "installed": [{"name": m["name"], "size_bytes": None, "modified_at": None, "quant": None,
                           "family": None, "param_size": None, "loaded": False} for m in rows or []],
            "ollama_version": {"version": None, "ok": None, "min": None},
            "ai_engine": None,
        }
    tags, loaded, version = await asyncio.gather(
        ollama_client.list_models(), ollama_client.ps(), ollama_client.server_version()
    )
    loaded_names = {m.get("name") or m.get("model") for m in loaded}
    # Ollama unreachable ⇒ both come back empty; distinguish by re-checking ps
    # only isn't reliable, so treat a successful (even empty) tags call as
    # reachable unless BOTH calls yielded nothing AND ps confirmed nothing.
    reachable = bool(tags) or bool(loaded)
    installed = []
    for m in tags:
        name = m.get("name") or m.get("model")
        details = m.get("details") or {}
        installed.append(
            {
                "name": name,
                "size_bytes": m.get("size"),
                "modified_at": m.get("modified_at"),
                "quant": details.get("quantization_level"),
                "family": details.get("family"),
                "param_size": details.get("parameter_size"),
                "loaded": name in loaded_names,
            }
        )
    installed.sort(key=lambda x: (x["name"] or "").lower())
    engine = await asyncio.to_thread(ollama_engine.describe, version.get("version"))
    return {"ollama_reachable": reachable, "installed": installed, "ollama_version": version,
            "ai_engine": engine}


# ─── Active role slots ───────────────────────────────────────────────────────


# No gate at this hop on purpose: the answer is the core's config read,
# which is an admin read there on the credentials forwarded below; a
# refused caller gets the core's 401 and nothing else (Ollama's list is
# only compared, never returned, unless the core answered 200).
@router.get("/active")
async def get_active(request: Request) -> Any:
    """The role slots (Q&A / tool / vision / STT) with their LIVE current
    model and change-tier, derived from the Domovoi server's editable-config
    registry. Proxied so the values reflect the Domovoi server's singleton,
    not the web process's stale copy.

    Each row also says:

    * ``model_source`` — where ``model`` came from: ``config`` (the live
      registry), ``startup`` or ``None``. The Whisper fields are in the
      registry's advanced section, which the core leaves out of a read that
      carries only the dashboard cookie (CORE-6: a reloaded tab keeps the
      cookie and loses the in-memory Bearer). The STT row then takes the
      Whisper settings the core read at boot from ``/v1/admin/hardware``'s
      ``stt`` block — the same household read the page's speech-recognition
      banner shows, which the cookie passes — so ``startup``. A setting saved since the boot isn't
      in that answer. ``None``: neither said, the model is unknown.
    * ``installed`` — Ollama roles: whether the model is in Ollama's
      installed list, compared the way the chat's vision check compares
      (``ollama_client.model_installed``); ``None`` when Ollama couldn't be
      asked or no model is set. STT: whether the Whisper model is in this
      host's model cache (``whisper_cache``); ``None`` for a name it
      doesn't know.
    * ``chat_model`` / ``chat_restart_required`` — Q&A and vision only: the
      model the dashboard's text chat uses for that role. The chat reads it
      from this process's settings, loaded when the dashboard started, so a
      model saved since then reaches the chat only after a restart. An
      install needs no restart: the chat asks Ollama on every send.
    """
    # Forward the caller's credentials: /v1/admin/config is admin-gated on
    # the core, and both processes validate against the same admin_sessions
    # table (design §7.3). Without this the hop is anonymous and the core
    # answers 401 no matter how many times the user logs in.
    headers = auth_forward_headers(request)
    if llm_endpoint.active():
        # Another server is asked (with its key) only for a caller the core
        # let through.
        status, payload = await get_admin("/v1/admin/config", headers=headers)
        tags = await ollama_client.tags_or_none() if status == 200 else None
    else:
        (status, payload), tags = await asyncio.gather(
            get_admin("/v1/admin/config", headers=headers),
            ollama_client.tags_or_none(),
        )
    if status != 200 or not isinstance(payload, dict):
        return bridge_response(status, payload)
    by_name = {f["name"]: f for f in payload.get("fields", [])}
    roles = []
    for role, field_name in ROLE_TO_FIELD.items():
        spec = by_name.get(field_name)
        row = {
            "role": role,
            "field": field_name,
            "model": (spec or {}).get("value"),
            "tier": (spec or {}).get("tier") or _FIELD_TIERS.get(field_name),
            "model_source": "config" if spec is not None else None,
        }
        if role == "stt":
            # Whisper is a model AND a device/compute pair; the STT catalog
            # marks the row that matches all of it as active.
            row["device"] = (by_name.get("whisper_device") or {}).get("value")
            row["compute_type"] = (by_name.get("whisper_compute_type") or {}).get("value")
            if spec is None:
                boot = await _whisper_at_startup(headers)
                if boot is not None:
                    row.update(
                        model=boot["model"],
                        device=boot.get("device"),
                        compute_type=boot.get("compute_type"),
                        model_source="startup",
                    )
            row["installed"] = _whisper_on_disk(row["model"])
        elif llm_endpoint.active():
            model = llm_endpoint.model(role)
            row.update(
                field=_REMOTE_ROLES[role][0], model=model, tier="reapply", model_source="config",
                installed=(ollama_client.model_installed(model, tags)
                           if tags is not None and model else None),
            )
        else:
            model = row["model"]
            row["installed"] = (
                ollama_client.model_installed(model, tags) if tags is not None and model else None
            )
            if role in _CHAT_ROLES:
                chat_model = getattr(core_settings, field_name, None)
                row["chat_model"] = chat_model
                row["chat_restart_required"] = bool(model) and not _same_ollama_model(
                    model, chat_model
                )
        roles.append(row)
    return {"roles": roles}


async def _whisper_at_startup(headers: dict[str, str]) -> dict[str, Any] | None:
    """The Whisper settings the core read at boot (``model``, ``device``,
    ``compute_type``), from ``/v1/admin/hardware``'s ``stt.configured``;
    None when the core didn't say."""
    status, payload = await get_admin("/v1/admin/hardware", headers=headers)
    if status != 200 or not isinstance(payload, dict):
        return None
    stt = payload.get("stt")
    configured = stt.get("configured") if isinstance(stt, dict) else None
    if not isinstance(configured, dict) or not configured.get("model"):
        return None
    return configured


def _whisper_on_disk(model: Any) -> bool | None:
    if not model:
        return None
    try:
        return whisper_cache.whisper_model_cached(str(model))
    except Exception:  # noqa: BLE001 — a hint, never a failure
        return None


def _same_ollama_model(a: str | None, b: str | None) -> bool:
    """The same model the way Ollama names them (case aside, a bare name
    is ``:latest``)."""
    return bool(b) and ollama_client.model_installed(a, [b])


class SetActiveBody(BaseModel):
    # Agreed that the model runs on the internet.
    confirm_internet_model: bool = False
    # The model@server keys of the cards agreed to.
    model_agreement_keys: list[str] = Field(default_factory=list, max_length=8)
    role: str
    model: str = Field(..., min_length=1, max_length=200)
    # STT only: the Whisper compute type the chosen catalog row runs at
    # ("auto", "int8", ...). Written alongside whisper_model so a row that
    # says int8 actually runs int8; the core validates it against the
    # device. Omitted = leave the compute type as it is.
    compute_type: str | None = Field(default=None, min_length=1, max_length=40)


# The security tier at this hop too (F-045): the core's config write is
# that tier, but an anonymous caller here was answered 409 ("not
# installed") or 401 depending on the model it named, before the core was
# ever asked.
@router.post("/active", dependencies=[Depends(require_admin_security)])
async def set_active(body: SetActiveBody, request: Request):
    """Switch the model in a role slot. Writes the mapped config field through
    the Domovoi server (validate → persist → live-apply where the tier allows).
    ``ollama_model``/``ollama_tool_model`` apply instantly (reapply);
    ``whisper_model`` needs a restart (surfaced in ``restart_required``).

    Guard rail: refuse to activate an Ollama model that isn't installed —
    the caller should pull it first. Whisper is exempt (faster-whisper cold-
    downloads from HuggingFace on first use; the page offers an explicit
    pre-fetch, but activation without it is still valid).

    For ``stt``, ``compute_type`` (optional) is written with the model as
    ``whisper_compute_type`` in the same config write, so the core checks
    it against the device and refuses the pair together (``rejected``)."""
    field = ROLE_TO_FIELD.get(body.role)
    if field is None:
        raise HTTPException(status_code=400, detail=f"unknown role {body.role!r}")
    if body.compute_type is not None and body.role != "stt":
        raise HTTPException(
            status_code=400, detail="compute_type only applies to the stt role"
        )

    if body.role in _REMOTE_ROLES and llm_endpoint.active():
        remote_field, key = _REMOTE_ROLES[body.role]
        status, payload = await post_admin(
            "/v1/admin/llm-endpoint", {key: body.model}, headers=auth_forward_headers(request),
        )
        if status != 200:
            return bridge_response(status, payload)
        if isinstance(payload, dict) and payload.get("saved") is False:
            return {"applied": [], "restart_required": [], "rejected": {
                remote_field: "Save the model server again on the dashboard's Models page first."}}
        # The answer a config write gives, which is what the apps read.
        return {"applied": [remote_field], "restart_required": [], "rejected": {}}

    if field in ("ollama_model", "ollama_tool_model", "ollama_vision_model"):
        tags = await ollama_client.list_models()
        installed_names = {m.get("name") or m.get("model") for m in tags}
        # Only enforce when Ollama is reachable (non-empty) — if it's down we
        # can't verify, so don't block a legitimate switch.
        if installed_names and body.model not in installed_names:
            raise HTTPException(
                status_code=409,
                detail=f"{body.model} is not installed — pull it first, then switch.",
            )

    changes: dict[str, str] = {field: body.model}
    if body.compute_type is not None:
        changes["whisper_compute_type"] = body.compute_type
    sent: dict[str, Any] = {"changes": changes}
    if body.confirm_internet_model:
        sent["confirm_internet_model"] = True
        changes["model_agreement_keys"] = body.model_agreement_keys
    status, payload = await post_admin(
        "/v1/admin/config",
        sent,
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


# ─── Hardware ────────────────────────────────────────────────────────────────


class SttEngineBody(BaseModel):
    use_host: bool


@router.post("/stt-engine", dependencies=[Depends(require_admin_mutation)])
async def set_stt_engine(body: SttEngineBody, request: Request):
    """Speech recognition on this Mac's graphics chip, on or off (admin;
    mac-installer PHASE8A-STT.md). The core's ``/v1/admin/stt-engine``: 409
    on a server with no speech service, where the page shows no switch."""
    return bridge_response(
        *await post_admin("/v1/admin/stt-engine", {"use_host": body.use_host}, headers=auth_forward_headers(request))
    )


# The core decides (a device read on /v1/admin/hardware, on the forwarded
# credentials): nothing of this process's goes into the answer.
@router.get("/hardware")
async def get_hardware(request: Request):
    """Live host hardware (GPUs + CPU/RAM/disk), proxied from the Domovoi server
    which owns the CUDA context. The denominator for fit badges."""
    return bridge_response(
        *await get_admin("/v1/admin/hardware", headers=auth_forward_headers(request))
    )


# The core decides, as for /hardware (/v1/admin/model-slots).
@router.get("/slots")
async def get_model_slots(request: Request):
    """How many requests the AI models answer at once, and why (the Models
    page's "Answers at once" card): proxied from the core, which owns the
    queue and the decision (``/v1/admin/model-slots``, domovoi/model_slots.py)."""
    return bridge_response(
        *await get_admin("/v1/admin/model-slots", headers=auth_forward_headers(request))
    )


class ModelSlotsBody(BaseModel):
    mode: Literal["auto", "1", "2", "3"]


@router.post("/slots", dependencies=[Depends(require_admin_mutation)])
async def set_model_slots(body: ModelSlotsBody, request: Request):
    """Set "Answers at once" (``ollama_parallel``: auto, 1, 2 or 3) through
    the core's config path; the core checks again within seconds and
    restarts its Ollama for a new number when nothing is asking it."""
    return bridge_response(
        *await post_admin("/v1/admin/config", {"changes": {"ollama_parallel": body.mode}},
                          headers=auth_forward_headers(request))
    )


@router.get("/memory", dependencies=[Depends(require_admin_read)])
async def get_memory(request: Request):
    """Where the server's memory goes (Settings → Health's memory row):
    totals, file cache, and each Domovoi service, container and the
    largest other programs by name. Proxied from the core's admin read
    ``/v1/admin/memory``, which owns the host (domovoi/host_memory.py);
    an admin read at both hops."""
    return bridge_response(
        *await get_admin("/v1/admin/memory", headers=auth_forward_headers(request), timeout=20.0)
    )


@router.get("/memory-use", dependencies=[Depends(require_admin_read)])
async def get_memory_use(request: Request):
    """Settings -> System -> Health -> Memory use (domovoi/smart_memory.py):
    the choice, the household's learned talking hours, what each voice
    model is kept loaded for now, the smaller tool model, and "using X GB
    now, up to Y GB". Admins only at both hops: the talking hours say when
    people are home. Proxied from the core's ``/v1/admin/memory-use``."""
    return bridge_response(
        *await get_admin("/v1/admin/memory-use", headers=auth_forward_headers(request), timeout=20.0)
    )


class MemoryUseBody(BaseModel):
    mode: Literal["smart", "always_ready", "lowest"]


@router.post("/memory-use", dependencies=[Depends(require_admin_security)])
async def set_memory_use(body: MemoryUseBody, request: Request):
    """Save Memory use (``memory_use``: smart, always_ready or lowest)
    through the core's config path, a security-tier admin write like every
    settings save. The loaded models take the new choice at once."""
    return bridge_response(
        *await post_admin("/v1/admin/config", {"changes": {"memory_use": body.mode}},
                          headers=auth_forward_headers(request))
    )


class HostLimitsBody(BaseModel):
    memory_gb: int | None = None
    processors: int | None = None
    restart_now: bool = False


@router.get("/host-limits", dependencies=[Depends(require_admin_read)])
async def get_host_limits(request: Request):
    """How much of the PC Domovoi may use (the Windows install; Health's
    "this PC" card): proxied from the core's admin read
    ``/v1/admin/host-limits`` (domovoi/host_limits.py)."""
    return bridge_response(
        *await get_admin("/v1/admin/host-limits", headers=auth_forward_headers(request))
    )


@router.post("/host-limits", dependencies=[Depends(require_admin_mutation)])
async def set_host_limits(body: HostLimitsBody, request: Request):
    """Set "Domovoi may use up to N GB / N processor cores" (null:
    automatic), optionally restarting Domovoi's Linux system now so it
    applies: the core writes the request DomovoiHost reads
    (``POST /v1/admin/host-limits``). An admin mutation at both hops."""
    return bridge_response(
        *await post_admin("/v1/admin/host-limits", body.model_dump(), headers=auth_forward_headers(request))
    )


# ─── Delete ──────────────────────────────────────────────────────────────────


@router.delete("/{name:path}", dependencies=[Depends(require_admin_mutation)])
async def delete_installed(name: str):
    """Delete an installed Ollama model from disk (``/api/delete``).
    Admin tier: it removes a model the household is using.

    When Ollama refuses, the detail is Ollama's own reason ("model 'x' not
    found"), not httpx's message: that was a status line, the URL and a
    link to MDN, which is what the Models page put in front of the person
    (2026-10-13)."""
    import httpx

    if ai_features.turned_off():
        raise ai_features.http_exception("removing a model")
    if llm_endpoint.active():
        raise HTTPException(status_code=409, detail=MODELS_ARE_ELSEWHERE)
    try:
        await ollama_client.delete_model(name)
    except httpx.HTTPStatusError as e:
        raise HTTPException(status_code=502, detail=f"Ollama said: {_ollama_reason(e.response)}")
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"delete failed: {e}")
    return {"deleted": name}


def _ollama_reason(resp: Any) -> str:
    """The ``error`` of an Ollama error body, else its HTTP status."""
    try:
        err = resp.json().get("error")
    except Exception:  # noqa: BLE001 — not JSON, or not an object
        err = None
    if isinstance(err, dict):
        err = err.get("message")
    return str(err)[:300] if err else f"HTTP {resp.status_code}"


# ─── Pull jobs ───────────────────────────────────────────────────────────────


# A household read (R8-MAIN151-7): it names every model being pulled.
@router.get("/jobs", dependencies=[Depends(require_device_read)])
async def get_jobs() -> dict[str, Any]:
    """Active + recently-finished pull jobs (``model_jobs``). The page shows a
    progress bar for pending/running and reconciles a just-completed one."""
    async with session_scope() as s:
        rows = await s.execute(
            text(
                """
                SELECT id, model, status, pct, status_text, error,
                       requested_at, updated_at, completed_at
                FROM model_jobs
                WHERE status IN ('pending', 'running')
                   OR completed_at > now() - interval '30 seconds'
                ORDER BY requested_at DESC
                """
            )
        )
        jobs = [_job_row(r) for r in rows.all()]
    return {"jobs": jobs}


class PullBody(BaseModel):
    model: str = Field(..., min_length=1, max_length=200)


@router.post("/pull", dependencies=[Depends(require_admin_mutation)])
async def start_pull(body: PullBody) -> dict[str, Any]:
    """Start (or attach to) a background pull for ``model``. Idempotent per
    model: if a pull is already in flight the existing job is returned rather
    than starting a duplicate transfer (enforced by the partial unique
    index).

    Admin tier, and a model reference that names its own registry host is
    checked against the outbound-URL rules first.

    409 under ``INTERNET_ACCESS=never`` before any job row is written and
    before Ollama is asked: Ollama is local, but its pull goes to the
    registry. A reference to a registry inside the house (a LAN host) is
    the one pull that stays allowed."""
    model = body.model.strip()
    # AI off: nothing is asked of the model server. "Turn on" (POST /ai)
    # turns it on first and then downloads.
    if ai_features.turned_off():
        raise ai_features.http_exception("model download")
    if llm_endpoint.active():
        raise HTTPException(status_code=409, detail=MODELS_ARE_ELSEWHERE)
    if egress.internet_turned_off() and not _local_registry(model):
        raise egress.http_exception("model download")
    await _check_registry_host(model)
    async with session_scope() as s:
        # Attach to an existing in-flight job for the same model.
        existing = (
            await s.execute(
                text(
                    """
                    SELECT id, model, status, pct, status_text, error,
                           requested_at, updated_at, completed_at
                    FROM model_jobs
                    WHERE model = :m AND status IN ('pending', 'running')
                    """
                ),
                {"m": model},
            )
        ).first()
        if existing is not None:
            return {"job": _job_row(existing), "attached": True}

        row = (
            await s.execute(
                text(
                    """
                    INSERT INTO model_jobs (model, status)
                    VALUES (:m, 'pending')
                    RETURNING id, model, status, pct, status_text, error,
                              requested_at, updated_at, completed_at
                    """
                ),
                {"m": model},
            )
        ).first()
        await s.execute(text("SELECT pg_notify('model_jobs_changed', 'created')"))
        await s.commit()
        job = _job_row(row)

    job_id = job["id"]
    _pull_tasks[job_id] = asyncio.create_task(
        _run_pull(job_id, model), name=f"model-pull-{job_id}"
    )
    return {"job": job, "attached": False}


@router.post(
    "/pull/{job_id}/cancel", dependencies=[Depends(require_admin_mutation)]
)
async def cancel_pull(job_id: int) -> dict[str, Any]:
    """Request cancellation of an in-flight pull. Cooperative: the streaming
    task checks the cancel flag between progress lines, aborts the transfer,
    and marks the job ``cancelled``. Admin tier, like the pull it stops.
    ``404`` for a job id there is no pull for (F-045: it answered 200
    ``{cancelled: N}`` for any number); a pull that already ended answers
    ``{cancelled: null, status}``: nothing was stopped."""
    async with session_scope() as s:
        row = (await s.execute(text("SELECT status FROM model_jobs WHERE id = :id"),
                               {"id": job_id})).first()
    if row is None and job_id not in _pull_tasks:
        raise HTTPException(status_code=404, detail=f"no pull {job_id}")
    if row is not None and row[0] not in ("pending", "running") and job_id not in _pull_tasks:
        return {"cancelled": None, "status": row[0]}
    _cancelled.add(job_id)
    task = _pull_tasks.get(job_id)
    if task is not None:
        task.cancel()
    # Best-effort immediate DB flip so the UI reacts even if the task already
    # exited; the task's own finally is idempotent.
    async with session_scope() as s:
        await s.execute(
            text(
                """
                UPDATE model_jobs
                   SET status = 'cancelled', updated_at = now(),
                       completed_at = now()
                 WHERE id = :id AND status IN ('pending', 'running')
                """
            ),
            {"id": job_id},
        )
        await s.execute(text("SELECT pg_notify('model_jobs_changed', 'cancelled')"))
        await s.commit()
    return {"cancelled": job_id}


# ─── The household's AI switch ──────────────────────────────────────────────
# Settings → Chat & AI → Models' "AI chat and questions" card (domovoi/ai_features.py).
# The switch itself is the core's ``ai_features`` setting, written through
# the same config path as every other setting; these two routes add what
# the card needs around it: the live answer (read from .env like the core
# reads it, not this process's stale settings copy), the download sizes,
# and "turn it on and download the models" as one press.

# The roles whose models the AI features need (not speech-to-text).
_AI_ROLES = ("qa", "tool", "vision")


async def _ai_reader_is_admin(request: Request | None) -> bool:
    """Whether this caller may read the AI card's detail: the admin read
    tier (a live Bearer, the dashboard cookie that renders admin state, or
    a box nobody has claimed yet), like ``require_admin_read``. A check
    that can't run is not an admin."""
    if request is None:
        return False
    try:
        result = await admin_auth.check_admin_request(request)
    except Exception:  # noqa: BLE001 — can't tell: the open answer only
        return False
    return result in ("ok", "pre-setup", "cookie-only")


@router.get("/ai")
async def get_ai_features(request: Request) -> dict[str, Any]:
    """The AI switch, tiered by who asks (security review R7: the open
    answer named the house's models and its internet answer).

    * Anyone (signed out, the household device token, a member's phone):
      ``{"enabled": bool}`` only, what the dashboard needs before sign-in.
      The shell's Chat link reads ``features.ai`` in ``/api/capabilities``;
      the phone apps don't call this route.
    * An admin (the admin read tier): the Models card's whole state,
      :func:`_ai_state`. The page reads it again on sign-in."""
    if not await _ai_reader_is_admin(request):
        return {"enabled": ai_features.stated_enabled()}
    return await _ai_state(request)


async def _ai_state(request: Request | None) -> dict[str, Any]:
    """The Models card's AI state, for an admin. ``models``: the qa / tool
    / vision role models with ``installed`` (None when Ollama or the
    config couldn't be asked) and ``download_gb`` (None for a model whose
    size the repo doesn't record); ``missing_gb``: what turning AI on
    would download, None when part of it is unknown; ``locked``: the
    server's environment sets it; ``internet_off``: the box stays off the
    internet."""
    status, payload = await get_admin("/v1/admin/config", headers=auth_forward_headers(request))
    by_name = (
        {f["name"]: f for f in payload.get("fields", [])}
        if status == 200 and isinstance(payload, dict) else {}
    )
    tags = await ollama_client.tags_or_none()
    models: list[dict[str, Any]] = []
    seen: set[str] = set()
    for role in _AI_ROLES:
        field_name = ROLE_TO_FIELD[role]
        spec = by_name.get(field_name)
        model = (spec or {}).get("value") if spec is not None else getattr(core_settings, field_name, None)
        model = str(model or "").strip()
        if not model:
            continue
        key = model.lower()
        installed = ollama_client.model_installed(model, tags) if tags is not None else None
        models.append(
            {
                "role": role,
                "model": model,
                "installed": installed,
                "download_gb": ai_features.MODEL_DOWNLOAD_GB.get(model),
                # The same model in two roles downloads once.
                "duplicate": key in seen,
            }
        )
        seen.add(key)
    missing = [m for m in models if m["installed"] is not True and not m["duplicate"]]
    if llm_endpoint.active():
        # Another server's models: nothing here is Domovoi's to download.
        models, missing = [], []
    missing_gb: float | None = 0.0
    for m in missing:
        if m["download_gb"] is None or m["installed"] is None:
            missing_gb = None
            break
        missing_gb = round((missing_gb or 0.0) + float(m["download_gb"]), 1)
    url = (by_name.get("ollama_url") or {}).get("value") or core_settings.ollama_url
    return {
        "enabled": ai_features.stated_enabled(),
        "locked": ai_features.locked(),
        # Why AI can't be turned on here (too little memory), else None.
        "memory_blocked": None if ai_features.stated_enabled() else ai_memory.refusal(str(url)),
        "ollama_reachable": tags is not None,
        "models": models,
        "missing": [m["model"] for m in missing],
        "missing_gb": missing_gb,
        "internet_off": egress.stated_policy() == "never",
    }


class AiFeaturesBody(BaseModel):
    enabled: bool
    # With enabled: start downloading the role models Ollama doesn't have.
    install: bool = False


@router.post("/ai", dependencies=[Depends(require_admin_mutation)])
async def set_ai_features(body: AiFeaturesBody, request: Request):
    """Turn the household's AI features on or off (admin). Writes
    ``ai_features`` through the core's config path (validate, persist to
    .env, apply live). With ``enabled`` and ``install``, then starts a pull
    for each role model Ollama doesn't have, exactly as Install does — the
    progress is the page's "Installs in progress" card. A pull that can't
    start (the internet answered never, Ollama down) is listed in
    ``pull_errors``; the switch stays as saved."""
    status, payload = await post_admin(
        "/v1/admin/config",
        {"changes": {"ai_features": body.enabled}},
        headers=auth_forward_headers(request),
    )
    if status != 200 or not isinstance(payload, dict):
        return bridge_response(status, payload)
    out: dict[str, Any] = {**payload, "pulls": [], "pull_errors": {}}
    off_switches.note_answer({"ai_features": body.enabled}, payload)
    if "ai_features" in (payload.get("rejected") or {}):
        return out
    if body.enabled and body.install:
        state = await _ai_state(request)
        for model in state["missing"]:
            try:
                res = await start_pull(PullBody(model=model))
                out["pulls"].append(res["job"])
            except HTTPException as e:
                out["pull_errors"][model] = str(e.detail)
            except Exception as e:  # noqa: BLE001 — one model's failure is reported, not raised
                out["pull_errors"][model] = str(e)
    return out


# ─── Pull task ───────────────────────────────────────────────────────────────


def registry_host(model: str) -> str | None:
    """The registry host a model reference names, or None when it uses the
    default registry. ``example.com/ns/model:tag`` and ``host:5000/m`` name
    one; ``llama3.2:3b`` and ``library/llama3.2`` do not — the first
    segment is only a host if it looks like one (a dot or a port)."""
    head = (model or "").strip().split("/")[0]
    if "/" not in (model or "") or not head:
        return None
    if "." not in head and ":" not in head and head != "localhost":
        return None
    return head


def _local_registry(model: str) -> bool:
    """Whether ``model`` names a registry inside the house. The default
    registry (no host in the reference) is registry.ollama.ai."""
    host = registry_host(model)
    if host is None:
        return False
    return egress.is_local_host(host.rsplit(":", 1)[0] if host.count(":") == 1 else host)


async def _check_registry_host(model: str) -> None:
    """400 when the model reference points the pull at a host the server
    must not fetch from."""
    host = registry_host(model)
    if host is None:
        return
    reason = await net_safety.acheck_outbound_url(
        f"https://{host}/", require_resolution=False
    )
    if reason is not None:
        raise HTTPException(
            status_code=400,
            detail=f"refusing to pull from this registry — {reason}",
        )


def _normalize_model_name(name: str) -> str:
    """Canonical form for comparing a requested pull name with ``/api/tags``:
    Ollama lists ``llama3.2`` as ``llama3.2:latest`` and strips the default
    registry/namespace, so do the same to both sides before comparing."""
    n = name.strip().lower()
    for prefix in ("registry.ollama.ai/library/", "registry.ollama.ai/", "library/"):
        if n.startswith(prefix):
            n = n[len(prefix):]
    if ":" not in n.rsplit("/", 1)[-1]:
        n = f"{n}:latest"
    return n


async def _confirm_installed(model: str) -> bool | None:
    """After a pull stream ends: is ``model`` actually on disk? ``True`` /
    ``False`` from Ollama's installed list; ``None`` when the list is empty
    (Ollama unreachable — can't tell either way, same posture as
    :func:`set_active`)."""
    tags = await ollama_client.list_models()
    raw = [m.get("name") or m.get("model") for m in tags if isinstance(m, dict)]
    names = {_normalize_model_name(str(n)) for n in raw if n}
    if not names:
        return None
    return _normalize_model_name(model) in names


#: Ollama's refusal of a model made for a later release (HTTP 412 on the
#: manifest, as an error line on the pull stream). Its own words send the
#: household to ollama.com, but Domovoi pins and verifies the Ollama it
#: installs (docs/LINUX_HOST.md ``OLLAMA_VERSION``).
_OLLAMA_TOO_OLD = re.compile(r"requires\s+a\s+newer\s+version\s+of\s+ollama", re.IGNORECASE)
def _pull_error_words(raw: str, running: str | None = None) -> str:
    """``raw`` as the job keeps it: plain words for "needs a newer Ollama",
    which depend on whose Ollama was asked and, for one Domovoi updates, on
    the version it runs (``running``); anything else as it is. Blocking
    (files, an address lookup)."""
    if not _OLLAMA_TOO_OLD.search(raw):
        return raw
    head = "This model needs a newer Ollama than "
    url = dialled(core_settings.ollama_url)
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        host = ""
    vm_host = host in ollama_engine.VM_HOST_NAMES
    if not vm_host and ai_memory.models_elsewhere(url):
        return head + "the model server Domovoi uses has. Whoever runs that server needs to update it."
    # Only an Ollama Domovoi's button moves (its own here, or a Mac's whose
    # side says so), and only what is true of it now. From inside a Mac's VM
    # without that, it may be one the household already had: not claimed.
    if ai_engine_host.host_engine() is not None if vm_host else ollama_engine.managed():
        then = {
            "installing": "the AI engine is being updated now, so try again in a few minutes",
            "ready": "update the AI engine on this page, then try again",
            "failed": "update the AI engine on this page, then try again",
        }.get(ollama_engine.describe(running)["installs"], "please choose a different model for now")
        return f"{head}this Domovoi uses: {then}, and don't install it by hand."
    return head + "the one this Domovoi uses. Please choose a different model for now."


async def _run_pull(job_id: int, model: str) -> None:
    """Stream the Ollama pull and persist throttled progress to ``model_jobs``,
    pg_notify-ing each write so the browser's progress bar tracks live. Marks
    the job done / failed / cancelled at the end. Exceptions never escape —
    they land on the row as ``error``.

    A failed pull is NOT an HTTP failure: Ollama answers ``POST /api/pull``
    with 200 and reports the problem as an error LINE on the stream —
    ``{"error": "pull model manifest: file does not exist"}`` for a model
    that isn't in the registry. That line has to be read out here; before
    it was, the loop ran off the end of a failed stream and the job landed
    ``done / 100%`` for a model that was never installed (F-011). Belt and
    braces, the model must also show up in Ollama's installed list once the
    stream ends."""
    last_pct: int | None = None
    last_text: str | None = None
    stream = None
    try:
        await _set_running(job_id)
        stream = ollama_client.pull_model(model)
        async for chunk in stream:
            if job_id in _cancelled:
                raise asyncio.CancelledError()
            # AI switched off while this ran: stop it, as below.
            if ai_features.turned_off():
                await _finish(job_id, "cancelled", error=PULL_CANCELLED_AI_OFF)
                return
            # The box was switched to "never" while this pull ran: stop it
            # (closing the stream makes Ollama abandon the transfer).
            if egress.internet_turned_off() and not _local_registry(model):
                egress.log_refusal("model download already running")
                await _finish(job_id, "cancelled", error=PULL_CANCELLED_INTERNET_OFF)
                return
            err = chunk.get("error")
            if err:
                raise RuntimeError(str(err))
            status_text = str(chunk.get("status") or "")[:200]
            pct = ollama_client.pct_from_progress(chunk)
            # Throttle: only write when the visible state actually moved.
            if pct != last_pct or status_text != last_text:
                last_pct, last_text = pct, status_text
                await _update_progress(job_id, pct, status_text)
        if await _confirm_installed(model) is False:
            raise RuntimeError(
                f"{model} is not in Ollama's installed list after the pull ended"
            )
        await _finish(job_id, "done", pct=100)
    except asyncio.CancelledError:
        await _finish(job_id, "cancelled")
    except Exception as e:
        log.warning("model pull %s (%s) failed: %s", job_id, model, e)
        # The log keeps Ollama's own words; the job says ours.
        running = None
        if _OLLAMA_TOO_OLD.search(str(e)):
            running = (await ollama_client.server_version()).get("version")
        words = await asyncio.to_thread(_pull_error_words, str(e), running)
        await _finish(job_id, "failed", error=words[:500])
    finally:
        if stream is not None and hasattr(stream, "aclose"):
            try:
                await stream.aclose()
            except Exception:  # noqa: BLE001 — closing is best effort
                pass
        _pull_tasks.pop(job_id, None)
        _cancelled.discard(job_id)


async def _set_running(job_id: int) -> None:
    async with session_scope() as s:
        await s.execute(
            text(
                "UPDATE model_jobs SET status='running', updated_at=now() "
                "WHERE id=:id AND status='pending'"
            ),
            {"id": job_id},
        )
        await s.execute(text("SELECT pg_notify('model_jobs_changed', 'running')"))
        await s.commit()


async def _update_progress(job_id: int, pct: int | None, status_text: str) -> None:
    async with session_scope() as s:
        await s.execute(
            text(
                """
                UPDATE model_jobs
                   SET pct = :pct, status_text = :st, updated_at = now(),
                       status = 'running'
                 WHERE id = :id AND status IN ('pending', 'running')
                """
            ),
            {"id": job_id, "pct": pct, "st": status_text},
        )
        await s.execute(text("SELECT pg_notify('model_jobs_changed', 'progress')"))
        await s.commit()


async def _finish(
    job_id: int, status: str, pct: int | None = None, error: str | None = None
) -> None:
    async with session_scope() as s:
        # Don't clobber a row a concurrent cancel already finalized.
        await s.execute(
            text(
                """
                UPDATE model_jobs
                   SET status = :status,
                       pct = COALESCE(:pct, pct),
                       error = :error,
                       updated_at = now(),
                       completed_at = now()
                 WHERE id = :id AND status IN ('pending', 'running')
                """
            ),
            {"id": job_id, "status": status, "pct": pct, "error": error},
        )
        await s.execute(text("SELECT pg_notify('model_jobs_changed', :r)"), {"r": status})
        await s.commit()


def _job_row(r: Any) -> dict[str, Any]:
    return {
        "id": int(r[0]),
        "model": r[1],
        "status": r[2],
        "pct": int(r[3]) if r[3] is not None else None,
        "status_text": r[4],
        "error": r[5],
        "requested_at": _iso(r[6]),
        "updated_at": _iso(r[7]),
        "completed_at": _iso(r[8]),
    }


def _iso(v: Any) -> str | None:
    return v.isoformat() if v is not None and hasattr(v, "isoformat") else v
