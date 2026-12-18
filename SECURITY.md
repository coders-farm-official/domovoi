# Security policy

Domovoi runs in people's homes, next to their microphones, music and
documents, so we take reports seriously and answer them. Thank you for
looking.

## Supported versions

| Version | Supported |
|---|---|
| The latest release (what the `stable` branch points at) | Yes |
| `main` | Yes: fixes land here first |
| Older releases | No: update first (Settings → System → About & updates → **Update Domovoi**), then check whether the problem is still there |

The Android app follows the same rule: the latest version on Google Play
and on the project's GitHub releases.

## How to report a vulnerability

Please don't open a public issue, discussion or Discord post for a
security problem.

1. **GitHub private vulnerability reporting (preferred).** On the
   repository page, open the **Security** tab and choose **Report a
   vulnerability**. The report stays private between you and the
   maintainers, and we can work on the fix together in a private fork.
2. **Email:** [info@codersfarm.org](mailto:info@codersfarm.org), if you
   can't use GitHub or prefer email. Put "Domovoi security" in the subject.

### What to include

- What the problem is, and what an attacker gains (read a file, run code,
  get past the admin password, reach the server from outside the house...).
- Where the attacker has to be: on the household's network, an enrolled
  device, a guest, a plugin, a web page a household member opens, or the
  internet.
- The version (Settings → System → About & updates), the host kind
  (Linux, or the Windows install), and the part involved (core, dashboard,
  a satellite, the Android app, a plugin).
- Steps to reproduce, or a proof of concept. Short is fine.
- Logs, if they help. Look through them first: the dashboard's
  **report a problem** (Help) builds a summary with the values it knows
  blanked out, and on Windows **Save logs for support...** in the tray
  icon's menu collects the logs. Neither catches everything, so please
  remove passwords, tokens, setup codes and addresses before you send.

## What happens next

- **We reply within 7 days** to say we have the report, and tell you
  whether we can reproduce it.
- We fix it on `main`, then ship the fix in a release, and say in the
  release notes what was fixed and who should update.
- We credit you in the release notes and the advisory, by the name or
  handle you give us, unless you'd rather not be named.
- **Coordinated disclosure:** please give us up to **90 days** from your
  report before you publish details. If a fix ships sooner, we agree a
  date with you; if we need longer, we ask you and say why. We publish a
  GitHub security advisory once the fix is out.

## Scope

In scope: everything in this repository that a household runs.

- The **core** (the voice service, port 6370) and the **web dashboard**
  (port 6369).
- **Satellites**: the Raspberry Pi satellite, a spare Linux or Windows PC
  as a room, and a phone or tablet in the Android app's room mode,
  including setup, pairing and the setup codes.
- The **Windows host**: `DomovoiSetup.exe`, the DomovoiHost service, the
  tray icon, and the Windows satellite Setup.
- The **Android app**.
- The **bundled radio plugin** (`plugins/radio/`) and Coders Farm's own
  first-party plugins.
- The **update path**: releases, the update unit, signatures and the
  update verifier.
- The **iPhone app** (`ios/`): in development, not yet released. Reports
  are welcome.
- The two features that reach the house from outside it, both over Tor
  onion services with client authorization (only devices holding a key
  can find the onion), and each connection then authenticated with a
  Noise handshake against that device's or house's own key:
  - **Friend Houses**: messages and shared lists between friends'
    houses. Off until an admin turns it on.
  - **Away chat**: a household member's paired phone chatting with its
    own house from away. It runs only once a phone has set it up at home,
    on the home network, with its device key, and an admin can turn it
    off; each connection runs a Noise IK handshake against the house's
    away key.

  Both stop when the household's internet answer is "never".
  [docs/SECURITY_PRIVACY.md](docs/SECURITY_PRIVACY.md) has the details
  ("Away chat" and "Friend Houses").

Out of scope:

- **Third-party plugins.** Report those to their publishers. A way for a
  plugin to get past what Domovoi's plugin runtime promises is in scope.
- **The household's own network**: router configuration, Wi-Fi security,
  port forwarding. The dashboard (6369) and the core (6370) are for the
  home network only and are never to be exposed to the internet; Friend
  Houses and away chat reach the house only through their Tor onion
  services, never through a forwarded port.
- Problems that need an attacker who already has the admin password, or a
  shell on the server, unless they reach further than that should allow.
- Known limits the threat model already states (below), unless you found a
  way around what it says holds.

## The threat model, briefly

Domovoi trusts the household's network: anything on the LAN can see what
the server is, and the daily features need the household **device token**
that every enrolled client presents. A one-time **setup code**, readable
only on the server, decides who sets the admin password, and a new room
joins only once an admin approves it. The **admin password** gates anything that runs code,
reaches a credential, or changes what the server or a satellite runs.
There is no TLS on the LAN, and port forwarding 6369 or 6370 is not
supported. What leaves the house is up to the household's internet answer
(Yes, Sometimes or No), and every outbound host is listed in
[docs/INTERNET.md](docs/INTERNET.md#egress-inventory).

The full threat model, what each credential protects, the outbound-fetch
rules and the hardening deliberately deferred are in
[docs/SECURITY_PRIVACY.md](docs/SECURITY_PRIVACY.md).

## Verifying a release

From 1.3.0, every file on a Domovoi release on GitHub can be checked
three ways. Releases made before it, or by the maintainers' local
fallback scripts, have the first two only.

- **`SHA256SUMS`** lists every file of the release with its SHA-256:
  `sha256sum -c SHA256SUMS --ignore-missing` (Linux, macOS, Git Bash), or
  compare `Get-FileHash -Algorithm SHA256 <file>` (PowerShell) with the
  file's line.
- **Signatures.** `DomovoiSetup.exe` is signed with Domovoi's release key
  (`DomovoiSetup.exe.sig`; a Windows install checks it before it updates),
  and so is `DomovoiSetup.manifest.json`, which names the release's tag and
  commit: from 1.5.0 a Linux server (and the Windows and Mac installs'
  Linux side) on the `stable` channel installs a commit only when that
  signed manifest names it, checked by the core and again by root's update
  verifier ([docs/LINUX_HOST.md, Release channels](docs/LINUX_HOST.md#release-channels)).
  The development channel (`main`) is unsigned, by choice. The APKs with the app's signing key, whose certificate SHA-256 the
  release notes give (`apksigner verify --print-certs <file>`).
- **Build provenance.** The release workflow
  (`.github/workflows/release.yml`) records a GitHub artifact attestation
  for each file: the file's SHA-256, the workflow that built it, the
  commit and the run. With the [GitHub CLI](https://cli.github.com/):

  ```bash
  gh attestation verify <file> -R coders-farm-official/domovoi --signer-workflow coders-farm-official/domovoi/.github/workflows/release.yml --source-ref refs/heads/main
  ```

  It passes only for a file with exactly those bytes, attested by the
  release workflow run from `main`. Leave out the last two options and it
  accepts an attestation from any workflow in the repository, which anyone
  with write access could add on a branch, so always give them (OPS-22,
  round 6). The release workflow attests only what its own signing job
  listed, after the owner approved the run; there is no provenance-only
  run any more (OPS-21). An attestation says where and how a file was
  built; it says nothing about whether the code in it is safe.

  The attestation itself is attached to the release, from December 2026:
  `domovoi-v<version>.intoto.jsonl`, the Sigstore bundle (one JSON line:
  the signed in-toto statement naming every file of the release by its
  SHA-256). A release that carries the Android app attaches the same file
  to the app's own release, `app-<versionName>` (the one F-Droid reads),
  since it names the APKs too. To check a file against that bundle rather
  than the copy GitHub stores, add `--bundle domovoi-v<version>.intoto.jsonl`
  to the command above. Releases made before it have no such file; their
  attestations are on GitHub only.

Each release also carries **software bills of materials** (SBOMs,
CycloneDX JSON), the third-party code it ships by name, version and
SHA-256: `domovoi-server.cdx.json` (the Python packages a server
installs), `domovoi-web.cdx.json` (the dashboard's bundled browser
libraries) and, on a release that carries the Android app,
`domovoi-android.cdx.json`. Any CycloneDX-aware scanner can check them
against vulnerability databases. They are in `SHA256SUMS` and attested
like every other file.

From 1.6.0 a release also carries **`domovoi-fh-direct-modules.tar`**: the
JavaScript modules of the fast-transfer helper (faster direct connections
between friend houses), made from `domovoi/fh_direct/package-lock.json` by
`scripts/dev/fh_direct_vendor.sh`, the same script CI runs. A server
downloads it from its own release and uses it only when its SHA-256 is the
one that version's code pins in `domovoi/fh_direct/vendor.json`; it never
runs npm. It is in `SHA256SUMS` and attested like every other file.

## Where the release key lives

- Releases are signed with a key held as a secret of the repository's
  `release` environment in GitHub Actions. The key is used only after the
  maintainer approves a release run.
- So signed updates protect a house on the `stable` channel from anything
  short of a takeover of the maintainer's own GitHub account (which uses
  two-factor sign-in), or code merged to `main`, which runs in the release
  job while the key is loaded (`scripts/release/finish_release.py` runs
  from `main`'s tip).
- A house on the `main` channel is not covered by signatures. It relies on
  TLS to GitHub only: whoever can change `main` can run code on that house
  at its next update.
- A hand-made install (`git clone`, then `provision.sh`) checks no release
  signature. The one-command Linux install and the Windows and Mac Setup
  do. If the repository has no `stable` branch, an install that asks for
  `stable` stops; it never falls back to `main`.
