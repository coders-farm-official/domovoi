#!/usr/bin/env bash
# The Ollama upgrade for real, on a throwaway Linux machine with systemd
# (CI's "ollama upgrade (real)" job; never a machine you keep: it installs
# Ollama into /usr/local as root).
#
# An Ollama as a house has it from the last release (the same release file,
# layout, unit, account and stamp as provision.sh's ollama step), a model
# pulled on it, then domovoi-ollama-upgrade.service, as the Models page's
# Update button starts it, against the release docs/LINUX_HOST.md pins: real
# download, real checksum, real swap. First once with a wrong checksum in the
# pin: the old Ollama must go on serving.
#
# What it can't show: a graphics card (the runner has none), WSL, a Mac, a
# power cut, or a release that fails to serve.
set -euo pipefail

REPO=$(cd "$(dirname "$0")/../.." && pwd)
[ "${DOMOVOI_OLLAMA_REAL_OK:-}" = 1 ] || { echo "set DOMOVOI_OLLAMA_REAL_OK=1 on a throwaway machine" >&2; exit 2; }

# What a 1.6.1 house runs (docs/LINUX_HOST.md at v1.6.1).
OLD_VERSION=0.34.4
OLD_SHA=c238986e61d40c0cc5f4a9b9e40b9eea104350b77efa34741fc134e105cb9533
ASSET=ollama-linux-amd64.tar.zst
# Apache-2.0, about 520 MB; the digest is the registry manifest's SHA-256.
MODEL=qwen3:0.6b
MODEL_DIGEST=7df6b6e09427a769808717c0a93cadc4ae99ed4eb8bf5ca557c90846becea435

NEW_VERSION=$(sed -n 's/^OLLAMA_VERSION=\([0-9][0-9.]*\)$/\1/p' "$REPO/docs/LINUX_HOST.md")
NEW_SHA=$(sed -n 's/^OLLAMA_SHA256=\([0-9a-f]\{64\}\)$/\1/p' "$REPO/docs/LINUX_HOST.md")
API=http://127.0.0.1:11434
WORK=/var/lib/domovoi-ollama-upgrade
STAMP=/usr/local/lib/ollama/.domovoi-provision

step() { printf '\n=== %s\n' "$*"; }
fail() {
  echo "FAILED: $*" >&2
  journalctl -u ollama --no-pager -n 60 >&2 || true
  exit 1
}
served() { curl -fsS --max-time 5 "$API/api/version" 2>/dev/null | sed -n 's/.*"version":"\([^"]*\)".*/\1/p'; }
wait_served() {
  local i
  for i in $(seq 1 180); do
    if [ "$(served)" = "$1" ]; then return 0; fi
    sleep 1
  done
  fail "Ollama does not serve $1 (it says '$(served)')"
}
check() { echo "ok: $1"; shift; "$@" || fail "$*"; }

step "Ollama $OLD_VERSION, as a house has it"
curl -fsSL --retry 5 -o /tmp/old.tar.zst "https://github.com/ollama/ollama/releases/download/v$OLD_VERSION/$ASSET"
echo "$OLD_SHA  /tmp/old.tar.zst" | sha256sum -c -
tar --zstd -xf /tmp/old.tar.zst -C /usr/local
rm /tmp/old.tar.zst
id -u ollama >/dev/null 2>&1 || useradd -r -s /bin/false -U -m -d /usr/share/ollama ollama
# The unit docs/LINUX_HOST.md gives (a test holds provision.sh's to it).
awk '/^\*\*`\/etc\/systemd\/system\/ollama.service`/ {p = 1; next}
     p && /^```ini$/ {c = 1; next} c && /^```$/ {exit} c {print}' "$REPO/docs/LINUX_HOST.md" >/etc/systemd/system/ollama.service
grep -qx 'ExecStart=/usr/local/bin/ollama serve' /etc/systemd/system/ollama.service || fail "no unit text"
printf '%s %s\n' "$OLD_VERSION" "$OLD_SHA" >"$STAMP"
systemctl daemon-reload
systemctl enable --now ollama.service
wait_served "$OLD_VERSION"
OLLAMA_HOST=127.0.0.1:11434 /usr/local/bin/ollama pull "$MODEL"
python3 "$REPO/scripts/dev/ollama_upgrade_probe.py" digest "$MODEL" "$MODEL_DIGEST"

# What a Domovoi update puts in place for the button.
install -d -m 0755 /usr/local/lib/domovoi-ollama-upgrade
install -m 0755 "$REPO/scripts/linux/ollama-upgrade.sh" /usr/local/lib/domovoi-ollama-upgrade/
install -m 0644 "$REPO/scripts/linux/units/domovoi-ollama-upgrade.service" /etc/systemd/system/
systemctl daemon-reload
pin() { printf '%s %s %s %s\n' "$NEW_VERSION" "$1" "$ASSET" /nonexistent/.env >/usr/local/lib/domovoi-ollama-upgrade/pin; }
press() {
  systemctl start domovoi-ollama-upgrade.service || {
    local rc=$?
    journalctl -u domovoi-ollama-upgrade --no-pager -n 40 || true
    return "$rc"
  }
}

step "a wrong checksum: the old Ollama goes on serving"
wrong=$(printf '0%.0s' $(seq 64))
pid_before=$(systemctl show -p MainPID --value ollama.service)
pin "$wrong"
rc=0
press || rc=$?
check "the upgrade fails" test "$rc" != 0
check "still $OLD_VERSION" test "$(served)" = "$OLD_VERSION"
check "never restarted" test "$(systemctl show -p MainPID --value ollama.service)" = "$pid_before"
check "the stamp is the old one" test "$(cat "$STAMP")" = "$OLD_VERSION $OLD_SHA"
check "and why" grep -q "did not match its checksum" "$WORK/status"
check "the wrong file is gone" test -z "$(find "$WORK" -name '*.part')"

step "the upgrade to $NEW_VERSION"
pin "$NEW_SHA"
press
journalctl -u domovoi-ollama-upgrade --no-pager -n 12 || true
check "serves $NEW_VERSION" test "$(served)" = "$NEW_VERSION"
check "the service is active" systemctl is-active --quiet ollama.service
check "the binary is the new one" grep -q "$NEW_VERSION" <(/usr/local/bin/ollama --version 2>&1)
check "the stamp is the pin" test "$(cat "$STAMP")" = "$NEW_VERSION $NEW_SHA"
check "nothing of the old one is left" test ! -e /usr/local/lib/.domovoi-ollama-upgrade
check "no status" test ! -e "$WORK/status"
check "no download left" test -z "$(find "$WORK" -name '*.part')"

step "the model pulled before the upgrade, on the new Ollama"
python3 "$REPO/scripts/dev/ollama_upgrade_probe.py" digest "$MODEL" "$MODEL_DIGEST"
python3 "$REPO/scripts/dev/ollama_upgrade_probe.py" chat "$MODEL"

step "a pull on the new Ollama keeps the registry's own manifest (the offline kit reads it)"
OLLAMA_HOST=127.0.0.1:11434 /usr/local/bin/ollama pull "$MODEL"
python3 "$REPO/scripts/dev/ollama_upgrade_probe.py" digest "$MODEL" "$MODEL_DIGEST"
new=/usr/share/ollama/.ollama/models/manifests-v2/ollama.com/library/${MODEL%:*}/${MODEL#*:}
check "it is under manifests-v2" test "$(sha256sum "$new" | cut -d' ' -f1)" = "$MODEL_DIGEST"

step "proved: $OLD_VERSION -> $NEW_VERSION in place on $(. /etc/os-release && echo "$PRETTY_NAME"), CPU only"
