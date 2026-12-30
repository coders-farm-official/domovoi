# The AI engine's own update: the server side, and what a host side plugs into

Ollama is updated only when an admin asks (Settings → Chat & AI → Models,
the "AI engine" card). A Domovoi update leaves it alone. Draft of
2026-12-29; the server side is built in the same pull request as this note.

## What the card reads

`GET /api/models/installed` (device read), field `ai_engine`, built by
`domovoi/ollama_engine.py`:

| field | meaning |
|---|---|
| `ships` | the Ollama version the button would install (null: not known) |
| `remote` | the configured Ollama is another computer's: never a button |
| `installs` | the state, below; null when current |
| `phase` | the step, while `installs` is `installing` |
| `reason` | one plain sentence, after a try that did not work |
| `on_hand` | the file is already there (an offline kit brought it) |

`installs`: `ready` and `failed` show the button; `installing` shows
progress; `needs-internet`, `not-ready`, `not-managed`, `kept`, `unknown`
show a sentence and no button.

`phase`: `downloading`, `unpacking`, `waiting` (for a reply or a model
download), `waiting-update` (for Domovoi's own update), `switching`, and for
a host side only `waiting-host` (asked, not picked up yet).

## The press

`POST /api/models/ai-engine/update` → core `POST
/v1/admin/ai-engine/update`. Admin security tier at both hops. The body is
empty: **no version, address or checksum ever travels from the request**.
Answers `{ok, error, in_progress}`. Refused while one runs, during a Domovoi
update or restart, and in any state but `ready` / `failed`.

## Linux and Windows (WSL), today

* Can it: Domovoi's `ollama.service` and provision.sh's stamp, root's `pin`
  file, and the sudoers grant (`sudo -n -l`).
* Press: `sudo -n systemctl --no-block start
  domovoi-ollama-upgrade.service`, the update button's way.
* Who writes what, all root's, read by the core:
  `/usr/local/lib/domovoi-ollama-upgrade/pin` (apply-update.sh: version,
  SHA-256, asset); in `/var/lib/domovoi-ollama-upgrade/`: `running`, `state`
  (the phase), `status` (the reason) and `kit-ready`
  (ollama-upgrade.sh and apply-update.sh).

## A Mac host: what it provides

The same route and card. The Mac side already talks to the core in the VM
over the loopback forward and writes `side.json` as root
(`domovoi/windows_side.py`, "A Mac install"); this reuses both.

1. **Can it** (a capability, not a platform check). `side.json` gains

   ```json
   "ai_engine": {"updates": 1, "version": "0.40.26"}
   ```

   `updates: 1`: this Mac side can upgrade Domovoi's own Ollama when asked.
   `version`: the release its own installed package pins (`pins.conf`), the
   only thing it will install. Leave the object out when the house uses an
   Ollama the Mac already had. Until a Mac says this, its card shows no
   button.
2. **Asking.** Poll, loopback only, as for updates:
   `GET /v1/mac/ai-engine` → `{"schema": 1, "request": {"id", "at"} | null,
   "busy": bool}`. `busy`: a Domovoi update or restart is under way; wait.
3. **Claiming** (one app of the signed-in accounts):
   `POST /v1/mac/ai-engine/claim` `{"request_id"}` → `{"claim"}`, or `409`.
4. **Progress**, at each step and at least every 5 minutes:
   `POST /v1/mac/ai-engine/report` `{"request_id", "claim", "phase"}`.
5. **Result**, the same route: `{"request_id", "claim", "outcome": "ok"}` or
   `{"request_id", "claim", "outcome": "failed", "reason": "<one plain
   sentence>"}`.
6. **What the Mac must hold to**, as the Linux script does: check the
   download's SHA-256 before unpacking; keep the old Ollama answering until
   the new one is ready; wait (bounded) for a reply or a model download; put
   the old one back if the new one does not answer; never run beside a
   Domovoi update; and take the Ollama step **out of the Mac part of a
   Domovoi update** (a repair or a fresh install still installs the pin).

A request nobody picks up shows as `installing` / `waiting-host` for 10
minutes, then `failed` ("The Mac did not pick it up..."). A claimed one with
no report for 30 minutes shows `failed`.
