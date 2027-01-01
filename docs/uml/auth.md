# Admin auth: setup, login, and gated requests

Domovoi's v1 admin model is deliberately small: **one admin password, claimed
on first run with a setup code that proves you own the server**, then bearer
tokens that sign out after 1 hour idle (an hour with no admin action),
under a 90-day cap. Ordinary household
actions use a weaker, separate credential, the household device token
([The gates](#the-gates)). The admin model is shared by both processes — a token minted
by the web dashboard (:6369) authorizes gated routes on the core (:6370),
because both validate against the same `admin_auth` / `admin_sessions`
tables. Sources of truth: `domovoi/admin_auth.py`, `domovoi/auth.py`,
`web/backend/api/auth.py`. The broader posture is in
[../SECURITY_PRIVACY.md](../SECURITY_PRIVACY.md).

## First-run setup

```mermaid
sequenceDiagram
    autonumber
    participant Op as Operator
    participant C as Core :6370 (boot)
    participant FS as ~/.domovoi/setup-code.txt
    participant W as Web :6369
    participant PG as Postgres

    C->>PG: any admin_auth row?
    alt unclaimed
        C->>FS: write 8-word setup code (reused across restarts)
        opt stdout is a terminal
            C->>C: print the code in the console banner
        end
        C->>C: log where the file is (never the code)
    else claimed
        C->>FS: delete any stale code file
    end

    Op->>W: open dashboard → GET /api/auth/status
    W-->>Op: {setup_complete:false} → setup screen
    Op->>W: POST /api/auth/setup {setup_code, password}
    Note over W: same per-source backoff as login —<br/>a wrong code is never free. 409 once<br/>setup is already done
    W->>FS: constant-time compare against the file
    W->>PG: INSERT admin_auth (argon2id password hash)
    W->>PG: mint first session (label "setup")
    W->>PG: rotate the household device token<br/>(one read during the open pre-setup window<br/>must not outlive it)
    W->>FS: delete setup-code.txt
    W-->>Op: {token} + session cookie — logged in
```

The setup code is 8 words from a 256-word list (64 bits of entropy, plain
ASCII so it survives any console). It is good for 24 hours; the next core
boot after that writes a fresh one (a restart inside the window reuses it).
Possessing it means you can read a file on
the server — that is the proof the claim step demands. `python -m
domovoi.main --reset-admin` on a claimed house makes a one-time reset code
instead (`domovoi/admin_reset.py`, `POST /api/auth/reset`); on a house never
set up it regenerates the setup code.

## Login and the token model

```mermaid
sequenceDiagram
    autonumber
    participant U as Browser / Android
    participant W as Web :6369
    participant PG as Postgres

    U->>W: POST /api/auth/login {password, label}
    W->>W: per-source failed-login backoff<br/>(1 s doubling, 5 min cap → 429 + Retry-After)
    W->>PG: verify argon2id hash
    W->>PG: INSERT admin_sessions — 256-bit token,<br/>only its sha256 stored, signs out 1 hour<br/>after its last admin action (90-day cap from creation)
    W-->>U: token (the only time it exists in the clear)<br/>+ SameSite=Strict cookie "domovoi_admin"
    Note over U: the cookie lets plain GET page loads render<br/>authenticated state, but it NEVER authorizes a<br/>mutation — CSRF: a cross-site POST carries<br/>nothing that authorizes it
    U->>W: subsequent requests: Authorization: Bearer <token>
    W->>PG: sha256 lookup — a READ moves nothing,<br/>an admin WRITE restarts the hour
```

The idle hour (`ADMIN_IDLE_TIMEOUT_MIN`, 1.4.0) counts only admin
actions: a `POST`/`PUT`/`PATCH`/`DELETE` that passed an admin write gate
with the Bearer (`admin_auth.is_admin_activity`). Polls, the status probe,
the device tier, sockets and reloads never move it, so a tab left open
overnight is signed out in the morning. Each sign-in is its own session
with its own clock; the tabs of the browser that signed in share it.

The dashboard keeps the token in page memory only. For a window after the
session's last admin action (60 minutes by default and at most,
`ADMIN_RELOAD_WINDOW_MIN`) a reloaded page takes its sign-in back with
`POST /api/auth/resume`: same origin only, with the resume key the sign-in
answer carried (kept in the page's own storage, V092), and the cookie is a
secret of its own, never the token. A resume is not an admin action.

Sessions are listable and revocable (`GET /api/auth/sessions`,
`DELETE /api/auth/sessions/{token_hash}`; `POST /api/auth/logout` revokes the
calling session, Bearer-only), and the password is changeable
(`POST /api/auth/password`, which signs every other session out).

Deferred, documented hardening backlog for v1: TLS and fingerprint pinning for
the dashboard and admin calls, which run over plain LAN HTTP. (Satellites are
not in that gap: each room is bound to a pairing token, see
[satellite-protocol.md](satellite-protocol.md#pairing-ws-auth).)

## The gates

Every protected endpoint uses one of these dependencies. They differ in what
they accept and in what happens **before setup has ever run**:

| Gate | Accepts | Pre-setup behavior | Used by |
|---|---|---|---|
| `require_admin` (`domovoi/auth.py`) | Bearer only | **Fails closed — 501 "auth not configured"** | Plugin management (install/confirm/enable/disable/uninstall/upgrade). Installing a plugin is code execution, so there is no grace period. Local dev uses the `domovoi plugin dev` CLI, which never crosses HTTP. |
| `require_admin_security` (`domovoi/admin_auth.py`) | Bearer only | **Fails closed — 501** | Config writes, a room's satellite settings, service restart, satellite code push, pairing preseed and reset, approving a parked satellite, satellite delete, device-token rotation, opening a drop-in from HTTP, pulling new code, clearing a container-guard tamper incident, the command recordings. These reach code, the microphone or the whole house, so `--reset-admin` closes them again until a new password exists. |
| `require_admin_security_read` | Bearer only | **Fails closed — 501** | The read half of the security tier: showing the household device token, and the command recordings' list and audio. The cookie never reads these: it reaches every port of the host. |
| `require_admin_mutation` | Bearer only | LAN-trust grace (allowed) | Other admin-only changes (for example stopping wake-word training or acknowledging a container-guard failure) — a fresh clone works before setup, and the moment a password exists the gate is real. |
| `require_device` / `require_device_read` / `require_device_media` | `X-Device-Token` (the household token, `household_device_tokens`) **or** an admin Bearer; the read half also takes the dashboard cookie and a `?device_token=` query for URLs a browser fetches; the media gate (the routes a page loads by URL: the core's own, a plugin's `@device_endpoint(by_url=True)` GETs, and every device-tier GET of a plugin that marks none) also takes the read-only media cookie on GET/HEAD | LAN-trust grace; the live-microphone socket has none | Ordinary household actions: playback, the room queue, chat, announcements, and reading back conversations and files. A room that is playing also lets a person with no credential at all pause, skip and edit its queue (guests; see [SECURITY_PRIVACY.md](../SECURITY_PRIVACY.md#guests-on-a-playing-room)). Wrong tokens are throttled like wrong passwords. |
| `require_admin_read` | Bearer **or** cookie | LAN-trust grace | Gated GETs whose responses carry secrets (e.g. config reads) — the cookie may render state, never mutate. |

```mermaid
sequenceDiagram
    autonumber
    participant CL as Client
    participant G as Gate (any process)
    participant PG as admin_sessions

    CL->>G: request with credentials (or not)
    G->>PG: classify: check_admin_request()
    alt valid Bearer
        G-->>CL: proceed (an admin write restarts the idle hour)
    else no admin_auth row yet
        alt plugin management
            G-->>CL: 501 — complete first-run setup first
        else daily-use surface
            G-->>CL: proceed (pre-setup LAN-trust grace)
        end
    else cookie only, on a mutation
        G-->>CL: 403 — cookies render GET state,<br/>never authorize mutations
    else nothing usable
        G-->>CL: 401 — admin session required
    end
```

The same default-DENY stance extends to plugin HTTP routes: every non-GET
route a plugin mounts under `/v1/plugins/<slug>/…` requires an admin session
unless the plugin author explicitly opted the endpoint out — and every
opt-out is listed on the install preview
([plugin-lifecycle.md](plugin-lifecycle.md)).
