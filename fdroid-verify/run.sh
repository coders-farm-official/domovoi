#!/bin/bash
# F-Droid verification of the app recipe (1.6.0, then 1.6.1) (temporary; branch
# wf/fdroid-verify-160, never merged). Runs as root inside F-Droid's
# buildserver image, the way fdroiddata's own "fdroid build" CI job does
# (fdroiddata .gitlab-ci.yml), for ONE versionCode:
#   rewritemeta (no changes), lint, scanner, then fdroid build --on-server,
#   whose `binary:` check compares the build with the signed APK on the
#   GitHub release; then apksigcopier compare on top.
# Usage: run.sh <versionCode> <abi>. The version and the versionCode are
# taken from the recipe (CurrentVersion, CurrentVersionCode: armeabi-v7a is
# base*10+1, arm64-v8a base*10+2), so a new app version needs no workflow
# change; the matrix's versionCode is only a fallback.
set -uo pipefail
ABI=$2
APP=com.domovoi.app
CI=/ci
VER=$(sed -n 's/^CurrentVersion: *//p' "$CI/fdroid-verify/$APP.yml" | tr -d '\r')
CVC=$(sed -n 's/^CurrentVersionCode: *//p' "$CI/fdroid-verify/$APP.yml" | tr -d '\r')
case "$ABI" in
  armeabi-v7a) VC=$(( CVC / 10 * 10 + 1 )) ;;
  arm64-v8a) VC=$(( CVC / 10 * 10 + 2 )) ;;
  *) VC=$1 ;;
esac
echo "recipe: $VER, $ABI is versionCode $VC"
DATA=$CI/fdroiddata
OUT=$CI/out
mkdir -p "$OUT"
RESULTS=$OUT/results.txt
: > "$RESULTS"
step() { echo; echo "======== $*"; }
result() { echo "$1: $2" | tee -a "$RESULTS"; }

cd "$DATA"
cp "$CI/fdroid-verify/$APP.yml" "metadata/$APP.yml"
chown -R "$(whoami)" .
mkdir -p build logs tmp unsigned

step "environment"
apt-get update -q
# shellcheck disable=SC1091
test -n "${fdroidserver:-}" || source /etc/profile.d/bsenv.sh
export ANDROID_HOME=/opt/android-sdk
sdkmanager "platform-tools" "build-tools;31.0.0" > /dev/null

# fdroidserver from git, as fdroiddata's CI pins it.
export fdroidserver=$CI/fdroidserver
rm -rf "$fdroidserver"
git clone --shallow-since=2026-07-13 https://gitlab.com/fdroid/fdroidserver.git "$fdroidserver"
git -C "$fdroidserver" config transfer.fsckObjects true
git -C "$fdroidserver" checkout -B master a35fdfddd9c66823987a410566a6101186e39c84
git -C "$fdroidserver" pull origin master --ff-only
export PATH="$fdroidserver:$PATH"
export PYTHONPATH="$fdroidserver:$fdroidserver/examples"
export PYTHONUNBUFFERED=true
export serverwebroot=/tmp
echo "fdroidserver $(git -C "$fdroidserver" rev-parse HEAD)" | tee -a "$RESULTS"
git -C "$home_vagrant/gradlew-fdroid" pull || true

step "rewritemeta"
cp "metadata/$APP.yml" /tmp/before.yml
if fdroid rewritemeta "$APP" && cmp -s /tmp/before.yml "metadata/$APP.yml"; then
  result rewritemeta "pass (no changes)"
else
  result rewritemeta "FAIL (it rewrites the file; diff below)"
  diff -u /tmp/before.yml "metadata/$APP.yml" | tee "$OUT/rewritemeta.diff"
  cp /tmp/before.yml "metadata/$APP.yml"
fi

step "lint"
if fdroid lint "$APP" 2>&1 | tee "$OUT/lint.log"; then
  if grep -qiE "warning|error" "$OUT/lint.log"; then result lint "warnings (see lint.log)"; else result lint pass; fi
else
  result lint FAIL
fi

step "build user"
apt-get install -y sudo openjdk-21-jdk-headless > /dev/null
update-alternatives --set java /usr/lib/jvm/java-21-openjdk-amd64/bin/java
for d in logs tmp unsigned "$home_vagrant/.android" "$home_vagrant/.gradle" "$home_vagrant/metadata"; do
  mkdir -p "$d"; chown -R vagrant "$d"
done
ln -sfn "$DATA/tmp" "$home_vagrant/tmp"
ln -sfn "$DATA/srclibs" "$home_vagrant/srclibs"
cp -R "$DATA/build" "$home_vagrant/build"
cp "metadata/$APP.yml" "$home_vagrant/metadata/"
chown -R vagrant "$home_vagrant" "$DATA"
export GRADLE_USER_HOME=$home_vagrant/.gradle
sysctl fs.inotify.max_user_watches=524288 || true
VPATH=$(sudo --user vagrant -i printenv PATH)
as_vagrant() {
  sudo --preserve-env --user vagrant env PATH="$fdroidserver:$VPATH" \
    PYTHONPATH="$fdroidserver:$fdroidserver/examples" PYTHONUNBUFFERED=true \
    TERM="${TERM:-dumb}" HOME="$home_vagrant" fdroid "$@"
}
cd "$home_vagrant"
ln -sfn "$DATA" "$home_vagrant/fdroiddata"

step "scanner"
if as_vagrant scanner --verbose --exit-code "$APP:$VC" 2>&1 | tee "$OUT/scanner.log"; then
  result scanner pass
else
  result scanner "FAIL (see scanner.log)"
fi
rm -rf "$home_vagrant/build/$APP"

step "build $APP:$VC ($ABI)"
# `sudo` is in the recipe; --on-server expects it, then uninstalls it.
if (unset CI; as_vagrant build --verbose --test --refresh-scanner --on-server --no-tarball "$APP:$VC") 2>&1 | tee "$OUT/build.log"; then
  result build pass
else
  result build FAIL
fi
apt-get install -y sudo > /dev/null 2>&1 || true

step "compare with the GitHub release"
UNSIGNED=$DATA/tmp/${APP}_${VC}.apk
BINARY=$DATA/tmp/binaries/${APP}_${VC}.binary.apk
mkdir -p "$OUT/apk"
[ -e "$UNSIGNED" ] && cp "$UNSIGNED" "$OUT/apk/"
if [ -e "$BINARY" ]; then
  result "fdroid binary check" "pass (it wrote $(basename "$BINARY"))"
else
  result "fdroid binary check" "FAIL (no binary.apk: no match, or the build didn't finish)"
fi
REL=$OUT/apk/domovoi-$VER-$ABI.signed-release.apk
curl -fsSL -o "$REL" "https://github.com/coders-farm-official/domovoi/releases/download/app-$VER/domovoi-$VER-$ABI.apk" || true
if [ -e "$UNSIGNED" ] && [ -e "$REL" ]; then
  python3 -m pip install --quiet --break-system-packages apksigcopier > /dev/null 2>&1 || apt-get install -y apksigcopier > /dev/null 2>&1 || true
  if apksigcopier compare "$REL" --unsigned "$UNSIGNED" 2>&1 | tee "$OUT/apksigcopier.log"; then
    result "apksigcopier compare" pass
  else
    result "apksigcopier compare" FAIL
  fi
  sha256sum "$UNSIGNED" "$REL" | tee -a "$RESULTS"
else
  result "apksigcopier compare" "not run (no unsigned APK or release APK)"
fi

cp -r "$DATA/logs" "$OUT/fdroid-logs" 2>/dev/null || true
chmod -R a+rX "$OUT"
echo; echo "======== results ($ABI, $VC)"; cat "$RESULTS"
! grep -qE "FAIL" "$RESULTS"
