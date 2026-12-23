# Setting up the release workflow (once)

`.github/workflows/release.yml` signs and publishes a release from GitHub
Actions, but only after the owner approves it, and only with secrets kept
in a GitHub **environment** named `release`. This is the one-time setup.
How a release then runs: [CONTRIBUTING.md, Releasing](../CONTRIBUTING.md#releasing).

You need: admin on `coders-farm-official/domovoi`, your release key's
private file and passphrase (the Windows update key, [WINDOWS_HOST.md, The
release key](../WINDOWS_HOST.md#the-release-key)), and your Android
keystore with its alias and passwords. None of these ever goes into the
repository, a chat, or a file other than the ones you already keep.

## 1. The environment and its approval

On github.com, in the repository:

1. **Settings → Environments → New environment**, name `release` (exactly),
   **Configure environment**.
2. **Required reviewers**: tick it, add yourself. Leave **Prevent
   self-review** off (you start the run and approve it). **Save protection
   rules**.
3. **Deployment branches and tags**: choose **Selected branches and tags →
   Add deployment branch or tag rule**, ref type *Branch*, pattern `main`,
   **Add rule**. Runs on any other branch can't reach the environment.
4. Leave **Wait timer** at 0. Don't add any of these secrets as repository
   secrets (Settings → Secrets and variables → Actions → *Repository
   secrets*): only as environment secrets of `release`, below.

## 2. The secrets

Six environment secrets of `release`. Add them with the GitHub CLI from
**Git Bash** (each reads the value from the file or from a hidden prompt,
so it is never shown or written anywhere), or on the web (**Settings →
Environments → release → Environment secrets → Add environment secret**,
pasting the value; clear the clipboard afterwards, and mind Windows'
clipboard history).

| secret | what |
|---|---|
| `RELEASE_SIGNING_KEY` | the release key's private file, all of its text (an OpenSSH ed25519 key, passphrase-protected) |
| `RELEASE_SIGNING_KEY_PASSPHRASE` | that key's passphrase |
| `ANDROID_KEYSTORE_B64` | the Android keystore file, base64 |
| `ANDROID_KEYSTORE_PASSWORD` | the keystore's password |
| `ANDROID_KEY_PASSWORD` | the key's own password; set it to the keystore's password when they are the same |

From Git Bash, in any folder (adjust the two paths if yours differ; these
are the defaults the docs and the scripts use):

```bash
R="--env release --repo coders-farm-official/domovoi"
gh secret set RELEASE_SIGNING_KEY $R < ~/.domovoi-release/domovoi-release
gh secret set RELEASE_SIGNING_KEY_PASSPHRASE $R      # prompts, hidden
base64 -w0 ~/domovoi-release.jks | gh secret set ANDROID_KEYSTORE_B64 $R
gh secret set ANDROID_KEYSTORE_PASSWORD $R           # prompts, hidden
gh secret set ANDROID_KEY_PASSWORD $R                # prompts, hidden
gh secret list $R                                    # names and dates only
```

One value is a **variable**, not a secret: `ANDROID_KEY_ALIAS`, the key's
alias (`domovoi` unless you chose another). It names the key and unlocks
nothing, and as a secret GitHub would mask it everywhere, including every
release file name it appears in, which dropped 1.3.0's hand-off to the
provenance job. **Settings → Environments → release → Environment
variables**, or:

```bash
gh variable set ANDROID_KEY_ALIAS $R --body domovoi
```

The same values from PowerShell, for the web form (each goes to the
clipboard, never the screen):

```powershell
Get-Content -Raw $HOME\.domovoi-release\domovoi-release | Set-Clipboard
[Convert]::ToBase64String([IO.File]::ReadAllBytes("$HOME\domovoi-release.jks")) | Set-Clipboard
Set-Clipboard -Value ' '   # afterwards
```

The key file must have plain LF line endings, as `ssh-keygen` writes it;
a copy that went through an editor with CRLF may not load.

There is no dry run for the secrets; the first release checks them, and a
wrong one stops it before anything is pushed: right after your approval
the job loads the release key into a throwaway ssh-agent and compares it
with `windows/installer/release-signing.pub`, and a wrong keystore
password or alias fails `apksigner`, which signs before `release.ps1`
pushes. Fix the secret and run the workflow again.

## 3. What else the workflow needs from the repository

- **Settings → Actions → General → Workflow permissions**: the default
  *Read repository contents* is fine: the workflow asks for each
  permission itself, per job: `contents: write` in the job that tags,
  publishes and pushes, `id-token: write` and `attestations: write` in the
  `attest` job alone (the build provenance; it has no secret), and the
  two secret-free jobs after the release (below). Tick **Allow GitHub
  Actions to create and approve pull requests**, or the `release-pr` job
  can't open the app release's pull request (it then says so, and gives
  the link to open it by hand). Artifact attestations need no other setup
  on a public repository.
- **Actions permissions**: if you ever restrict which actions may run,
  allow the ones the workflow uses, each pinned by commit SHA:
  `actions/checkout`, `actions/upload-artifact` and
  `actions/download-artifact` (the SBOMs), and
  `actions/attest-build-provenance` with the `actions/attest` it runs.
- **Pushes by the workflow.** It pushes with the run's own `GITHUB_TOKEN`
  (the `github-actions[bot]` account): the tag `v<version>`, `stable`
  (fast-forward only, never forced) and, when the Android app changed, the
  branch `release/v<version>` with the `android: release <v>` commit on it
  and its tags. It never pushes `main`, which takes changes only through
  pull requests (the rule *Main through pull requests*, no bypass): its
  `release-pr` job opens the pull request `release/v<version>` → `main`,
  starts CI on the branch and turns on auto-merge (merge commit), and the
  owner approves it. The **finish the release** job waits for that merge,
  so an app release asks for the environment's approval twice (signing the
  app, then finishing). So the rule stays **Active** during a release
  ([CONTRIBUTING.md, "Releasing"](../CONTRIBUTING.md)). For that job,
  **Settings → Actions → General → Workflow permissions → Allow GitHub
  Actions to create and approve pull requests** must be ticked; if it
  isn't, the job says so and the owner opens the pull request from the
  link in its summary. Its permissions are `pull-requests: write`,
  `actions: write` (the CI dispatch) and `contents: write` (auto-merge);
  `publish-provenance` has `contents: write` alone, to attach the
  attestation bundle. Neither has a secret or a checkout. `stable`
  has no rule of its own. The deletion and force-push rules are harmless to
  a release (the workflow never does either), so keep them on for `main`
  and `stable` at all times, separately from the pull-request rule. A tag
  ruleset or a rule on `stable`, if you add one, must let
  `github-actions[bot]` create tags and fast-forward `stable`. What these
  settings do and don't bound, and the options:
  [SECURITY_PRIVACY.md, "The release pipeline"](../SECURITY_PRIVACY.md#the-release-pipeline-what-githubs-settings-bound-and-what-they-dont).
- A push made with `GITHUB_TOKEN` starts no workflow, so the release commit
  can't trigger CI or another release.

## 4. Rotating or removing

Replace a secret by setting it again (same command). To stop releases from
Actions, delete the `release` environment: the job can't start without it,
and the local scripts keep working. If a secret may have leaked, rotate it
where it lives (a new release key needs a Setup run by hand on each Windows
PC; the Android key can't change without phones refusing the update) and
remove the environment until then.
