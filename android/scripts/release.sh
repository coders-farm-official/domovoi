#!/usr/bin/env bash
# Publish a release of the Domovoi Android app: build the per-ABI release
# APKs in the pinned Linux build image (android/build-env/build.sh, through
# Docker: the same bytes CI and F-Droid build from that commit; it stops
# when Docker isn't running, and only --no-container builds with ./gradlew
# here instead, said loudly), sign them
# with YOUR release key (apksigner --alignment-preserved), check the
# signature copies onto the unsigned build unchanged (apksigcopier compare,
# what F-Droid does) and check them the way a Domovoi server will, write
# android/release.json, commit it ("android: release
# <v>") and push it to the branch's upstream, then publish the
# GitHub release v<Domovoi's version> (pyproject.toml's, NOT the app's
# versionName: owner decision 2026-11-14) on coders-farm-official/domovoi
# with gh, tagged at THAT commit (so the tag holds the manifest naming its
# own APKs), tag the commit they were built from app-<versionName> (what
# F-Droid builds), and download each file back by the manifest's URL. Run it
# only for a release that changes the app; a release that doesn't is
# scripts/release/finish-release.sh alone (android/README.md, "Publishing
# a release"). A run that
# stops after the commit (a failed push, gh or download) carries on from
# the release commit when run again; nothing is built or signed again.
# Then scripts/release/finish-release.sh adds the Windows Setup, one
# SHA256SUMS and the notes, publishes the app tag's own release
# app-<versionName> (the same APKs, for F-Droid; never Latest), and moves
# the stable branch.
#
# Run by the owner on his own machine (the release workflow,
# .github/workflows/release.yml, runs release.ps1 instead). The
# keystore's path and passwords are asked for here (never written to a
# file, a log, or a command line: apksigner reads the passwords from this
# script's environment for the one call that needs them). The twin of this
# script for PowerShell is release.ps1 beside it; android/README.md,
# "Publishing a release", says when to run which.
#
#   bash android/scripts/release.sh                  # build, sign, check, commit + push the manifest, publish
#   bash android/scripts/release.sh --no-publish     # build, sign, check; stop before git and GitHub
#   bash android/scripts/release.sh --skip-build     # sign what the last build left (after a failed signing)
#   bash android/scripts/release.sh --no-container   # build with ./gradlew here, not in the pinned image (not reproducible)
#   bash android/scripts/release.sh --no-copy-check  # skip the apksigcopier check (else a run that can't make it stops)
#   bash android/scripts/release.sh --prerelease     # a pre-release (off: every release is a full one, rc's included)
#   bash android/scripts/release.sh --keystore ~/domovoi-release.jks --alias domovoi
#
# Needs: Docker (a Linux engine) for the build, a JDK (JAVA_HOME or java on
# PATH) and the Android SDK with build-tools 35.0.0 for signing, Python
# 3.11+ (the server's own check), git with push access, and gh signed in to
# an account that may publish releases on the repository.
set -euo pipefail

REPO_SLUG="coders-farm-official/domovoi"
BUILD_TOOLS="35.0.0"
ABIS=(arm64-v8a armeabi-v7a)
PACKAGE="com.domovoi.app"

publish=1
build=1
container=1
copy_check=1
prerelease=0
keystore=""
alias_name=""
while [ $# -gt 0 ]; do
  case "$1" in
    --no-publish) publish=0 ;;
    --skip-build) build=0 ;;
    --no-container) container=0 ;;
    --no-copy-check) copy_check=0 ;;
    --prerelease) prerelease=1 ;;
    --keystore) keystore="${2:?--keystore needs a path}"; shift ;;
    --alias) alias_name="${2:?--alias needs a name}"; shift ;;
    -h|--help) sed -n '2,44p' "$0"; exit 0 ;;
    *) echo "unknown option: $1 (see --help)" >&2; exit 64 ;;
  esac
  shift
done

die() { echo "release: $*" >&2; exit 1; }

# Why a tool failed: a headline (the first line that says so), then its whole
# output, stdout and stderr, the last 60 lines at most. The signing passwords
# reach the tools only through the environment and the tools don't print them,
# but any secret's value that did turn up is replaced before anything is shown.
show_tool_error() {
  local out="$1" name value total
  [ -n "$out" ] || return 0
  for name in DOMOVOI_RELEASE_KS_PASS DOMOVOI_RELEASE_KEY_PASS ANDROID_KEYSTORE_PASSWORD ANDROID_KEY_PASSWORD GH_TOKEN GITHUB_TOKEN; do
    value="${!name:-}"
    [ -n "$value" ] && out="${out//"$value"/***}"
  done
  printf '%s\n' "$out" | grep -m1 -E 'ERROR|Exception|Failed|failed' | sed 's/^/  /' >&2 || true
  total="$(printf '%s\n' "$out" | wc -l)"
  if [ "$total" -gt 60 ]; then
    echo "  (the tool's output, last 60 of $total lines)" >&2
  else
    echo "  (the tool's whole output)" >&2
  fi
  printf '%s\n' "$out" | tail -n 60 | sed 's/^/    /' >&2
}
say() { echo "release: $*"; }

here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
cd "$repo"

# ─── tools ───────────────────────────────────────────────────────────────
if [ -n "${JAVA_HOME:-}" ] && [ -x "$JAVA_HOME/bin/java" ] || [ -x "${JAVA_HOME:-}/bin/java.exe" ]; then
  java="$JAVA_HOME/bin/java"
else
  java="$(command -v java || true)"
fi
[ -n "$java" ] || die "no Java: install a JDK 17+ and set JAVA_HOME"

sdk=""
for candidate in "${ANDROID_HOME:-}" "${ANDROID_SDK_ROOT:-}"; do
  [ -n "$candidate" ] && [ -d "$candidate" ] && { sdk="$candidate"; break; }
done
if [ -z "$sdk" ] && [ -f android/local.properties ]; then
  sdk="$(sed -n 's/^sdk\.dir=//p' android/local.properties | head -n1 | sed 's/\\:/:/g; s/\\\\/\//g')"
fi
if [ -z "$sdk" ]; then
  for candidate in "${LOCALAPPDATA:-}/Android/Sdk" "$HOME/Android/Sdk" "$HOME/Library/Android/sdk"; do
    [ -d "$candidate" ] && { sdk="$candidate"; break; }
  done
fi
[ -n "$sdk" ] && [ -d "$sdk" ] || die "no Android SDK found (set ANDROID_HOME)"
bt="$sdk/build-tools/$BUILD_TOOLS"
apksigner_jar="$bt/lib/apksigner.jar"
[ -f "$apksigner_jar" ] || die "no build-tools $BUILD_TOOLS in $sdk (sdkmanager \"build-tools;$BUILD_TOOLS\")"
zipalign="$bt/zipalign"; aapt2="$bt/aapt2"

# Docker with a Linux engine: the release build's pinned image runs there
# (android/build-env/build.sh), and so does apksigcopier.
have_docker=0
if command -v docker >/dev/null 2>&1 && [ "$(docker info --format '{{.OSType}}' 2>/dev/null || true)" = linux ]; then
  have_docker=1
fi
build_env="$repo/android/build-env/build.sh"

python=""
for candidate in python3 python; do
  if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    python="$candidate"; break
  fi
done
[ -n "$python" ] || die "no Python 3.11+ (it runs the server's own check of the APKs)"
# R8M-ROOT-2: an app that carries the DAC2 handshake is not released under the
# version at which the house starts pinning it (release.yml runs the same check).
# A --no-publish rehearsal is told, not stopped: nothing it makes is published.
if ! "$python" scripts/release/check_dac2_floor.py; then
  [ "$publish" = 1 ] && die "the DAC2 floor check refuses this tree (scripts/release/check_dac2_floor.py)"
  echo "warning: the DAC2 floor check refuses this tree; going on only because --no-publish publishes nothing" >&2
fi
# R8M-CALLSNATIVE-1: the apps pin the calls library the sources are (none staged).
if ! "$python" scripts/release/check_tor_pin.py; then
  [ "$publish" = 1 ] && die "the Tor library pin check refuses this tree (scripts/release/check_tor_pin.py)"
  echo "warning: the Tor library pin check refuses this tree; going on only because --no-publish publishes nothing" >&2
fi
if ! "$python" scripts/release/check_calls_pin.py; then
  [ "$publish" = 1 ] && die "the calls library pin check refuses this tree (scripts/release/check_calls_pin.py)"
  echo "warning: the calls library pin check refuses this tree; going on only because --no-publish publishes nothing" >&2
fi
if [ "$publish" = 1 ]; then
  command -v gh >/dev/null 2>&1 || die "no gh (GitHub CLI): install it and run gh auth login, or use --no-publish"
  command -v curl >/dev/null 2>&1 || die "no curl (it checks the published files)"
fi
# No program from inside this checkout (a PATH entry pointing into it).
for tool in git gh curl; do
  found="$(command -v "$tool" 2>/dev/null || true)"
  case "$found" in "$repo"/*) die "$tool resolves to $found, inside the checkout: refusing to run it" ;; esac
done
if [ "$publish" = 1 ]; then
  # origin, every fetch and push URL, is the GitHub repository: the release
  # commit and its tag are pushed there, and gh makes the release on GitHub.
  urls="$(git remote get-url --all origin && git remote get-url --push --all origin)" \
    || die "this checkout has no remote named origin"
  while read -r url; do
    [ -n "$url" ] || continue
    if [ -n "${DOMOVOI_RELEASE_ORIGIN_URL:-}" ]; then
      [ "${url%/}" = "${DOMOVOI_RELEASE_ORIGIN_URL%/}" ] && continue
    elif printf '%s\n' "$url" | grep -Eqi '^(https://github\.com/|ssh://git@github\.com/|git@github\.com:)coders-farm-official/domovoi(\.git)?/?$'; then
      continue
    fi
    die "origin is $url, not github.com/$REPO_SLUG: the release commit and its tag go there, the release to GitHub"
  done <<<"${urls//$'\r'/}"
fi

sha256() { "$python" -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$1"; }

# ─── the source ──────────────────────────────────────────────────────────
[ -z "$(git status --porcelain)" ] || die "the checkout has uncommitted changes: commit or stash them first, so the release is one commit"
commit="$(git rev-parse HEAD)"

# Fields of a manifest's release (a file, or - for stdin), "-" for none.
read_release='import json, sys
try:
    text = sys.stdin.read() if sys.argv[1] == "-" else open(sys.argv[1], encoding="utf-8").read()
    rel = json.loads(text).get("release") or {}
except (OSError, ValueError):
    rel = {}
print(" ".join(str(rel.get(k) or "-") for k in sys.argv[2:]))'
release_fields() { "$python" -c "$read_release" "$@" | tr -d '\r'; }

# The base versionCode (build.gradle.kts's) a manifest's release (a file, or
# - for stdin) was built from: version_code / 10 when every APK entry names
# its own code (per-ABI codes), else version_code; 0 for none.
released_base_py='import json, sys
try:
    text = sys.stdin.read() if sys.argv[1] == "-" else open(sys.argv[1], encoding="utf-8").read()
    rel = json.loads(text).get("release") or {}
except (OSError, ValueError):
    rel = {}
code = int(rel.get("version_code") or 0)
apks = rel.get("apks") or []
print(code // 10 if apks and all(isinstance(e, dict) and "version_code" in e for e in apks) else code)'
released_base() { "$python" -c "$released_base_py" "$@" | tr -d '\r'; }

# A release commit at HEAD: android/release.json, committed on top of the
# commit its APKs were built from (and nothing else changed), by an earlier
# run that stopped before it finished. Then this run carries on from there.
resume=0
read -r built_from head_version head_code head_cert head_tag <<<"$(release_fields android/release.json commit version_name version_code cert_sha256 tag)"
if printf '%s\n' "$built_from" | grep -Eq '^[0-9a-f]{40}$' && [ "$built_from" != "$commit" ] \
    && git merge-base --is-ancestor "$built_from" "$commit" 2>/dev/null \
    && [ "$(git diff --name-only "$built_from" "$commit")" = "android/release.json" ]; then
  resume=1
fi

# The branch the release commit goes on: HEAD must be its tip on GitHub
# (the release is committed on top of it, and the tag points there).
branch=""; upstream=""
if [ "$publish" = 1 ]; then
  git fetch --quiet origin || die "git fetch origin failed"
  branch="$(git symbolic-ref --quiet --short HEAD)" || die "HEAD is not on a branch: switch to the branch the release goes on (git switch main)"
  [ "$(git rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>/dev/null || true)" = "origin/$branch" ] \
    || die "$branch does not track origin/$branch (git branch --set-upstream-to=origin/$branch)"
  upstream="$(git rev-parse "origin/$branch")"
  if [ "$upstream" != "$commit" ] && { [ "$resume" = 0 ] || [ "$upstream" != "$built_from" ]; }; then
    if git merge-base --is-ancestor "$commit" "$upstream"; then
      die "origin/$branch has commits this checkout lacks: git pull --ff-only, then run again"
    fi
    [ "$resume" = 0 ] || die "origin/$branch moved on after this release's commit was made here: drop it (git reset --keep HEAD~1), git pull --ff-only, and run again (the APKs are built and signed again)"
    die "commit ${commit:0:12} is not on GitHub yet: push it first (the release is committed on top of it, and its tag points there)"
  fi
fi

signed="android/app/build/outputs/apk/release-signed"
is_prerelease=0

# The commit the tag names on GitHub (an annotated tag peeled to its
# commit), or nothing; fails when ls-remote does.
remote_tag_commit() {
  local out sha ref plain="" peeled=""
  out="$(git ls-remote origin "refs/tags/$tag" "refs/tags/$tag^{}")" || return 1
  while read -r sha ref; do
    [ "$ref" = "refs/tags/$tag^{}" ] && peeled="$sha"
    [ "$ref" = "refs/tags/$tag" ] && plain="$sha"
  done <<<"$out"
  printf '%s' "${peeled:-$plain}"
}

# Check the release commit is exactly android/release.json on top of the
# commit the APKs were built from, push it and its tag to GitHub together
# (unless GitHub has them), publish the release at that tag (unless it
# exists), check the tag is that commit, and download each file back by the
# URL android/release.json names.
publish_release() {  # publish_release RELEASE_COMMIT BUILT_FROM EXISTS(0|1)
  local release_commit="$1" built_from_commit="$2" exists="$3" work m_commit m_cert m_version notes flag kind tagged parent remote_tag local_tag app_tag remote_app
  local refspecs=()
  parent="$(git rev-parse --verify --quiet "$release_commit^" || true)"
  if [ "$parent" != "$built_from_commit" ] \
      || [ "$(git diff --name-only "$built_from_commit" "$release_commit")" != "android/release.json" ]; then
    die "the release commit ${release_commit:0:12} is not android/release.json on top of ${built_from_commit:0:12}, the commit the APKs were built from: refusing to tag it"
  fi
  m_commit="$(git show "$release_commit:android/release.json" | release_fields - commit)"
  [ "$m_commit" = "$built_from_commit" ] \
    || die "the release commit's android/release.json doesn't name $built_from_commit as the commit its APKs were built from"

  remote_tag="$(remote_tag_commit)" || die "git ls-remote origin failed"
  [ -z "$remote_tag" ] || [ "$remote_tag" = "$release_commit" ] \
    || die "the tag $tag already exists on GitHub at another commit ($remote_tag): a published tag never moves"
  # A tag of that name only here would stop the tag being fetched after publishing.
  local_tag="$(git rev-parse --quiet --verify "refs/tags/$tag^{commit}" || true)"
  [ -z "$local_tag" ] || [ "$local_tag" = "$release_commit" ] \
    || die "this checkout has a tag $tag at ${local_tag:0:12} that GitHub doesn't: delete it (git tag -d $tag) and run again"
  # The app tag: app-<versionName>, lightweight, on the commit the APKs were
  # built from (F-Droid builds that commit).
  m_version="$(git show "$release_commit:android/release.json" | release_fields - version_name)"
  app_tag="app-$m_version"
  remote_app="$(git ls-remote origin "refs/tags/$app_tag")" || die "git ls-remote origin failed"
  remote_app="${remote_app%%[[:space:]]*}"
  [ -z "$remote_app" ] || [ "$remote_app" = "$built_from_commit" ] \
    || die "the app tag $app_tag already exists on GitHub at another commit ($remote_app): a published tag never moves"
  # The branch and the tag in one atomic push: a tag pushed meanwhile by
  # anyone else fails both, so gh never attaches the release elsewhere.
  [ "$upstream" = "$release_commit" ] || refspecs+=("$release_commit:refs/heads/$branch")
  [ -n "$remote_tag" ] || refspecs+=("$release_commit:refs/tags/$tag")
  [ -n "$remote_app" ] || refspecs+=("$built_from_commit:refs/tags/$app_tag")
  if [ "${#refspecs[@]}" -gt 0 ]; then
    say "pushing the release commit ${release_commit:0:12} to origin/$branch, tagging it $tag and the build commit ${built_from_commit:0:12} $app_tag, together…"
    git push --atomic --quiet origin "${refspecs[@]}" \
      || die "the push failed (nothing was pushed): android/release.json is committed here but not on GitHub. Fix that and run this script again; it carries on from the release commit (nothing is signed again)"
  fi
  work="$(mktemp -d)"
  # (tr: a Windows Python ends its lines with CR LF.)
  git show "$release_commit:android/release.json" | "$python" -c 'import json, sys
for e in json.load(sys.stdin)["release"]["apks"]:
    print(e["abi"], e["file"], e["sha256"], e["url"])' | tr -d '\r' > "$work/apks"
  if [ "$exists" = 0 ]; then
    read -r m_commit m_cert <<<"$(git show "$release_commit:android/release.json" | release_fields - commit cert_sha256)"
    notes="$signed/NOTES.md"
    {
      echo "Domovoi $tag. The Android app $version_name (versionCode $version_code), built from $m_commit; the release is tagged at $release_commit, which adds android/release.json naming these files. scripts/release/finish-release adds the Windows Setup, SHA256SUMS for every file and the release notes."
      echo
      echo "Install the app from your own Domovoi server: on the dashboard, Settings → Rooms → add a spare device (for a room) or Settings → Phones & browsers → get the Domovoi app. The server checks these files against android/release.json before it hands them out."
      echo
      echo "| file | for | SHA-256 |"
      echo "|---|---|---|"
      while read -r abi file sha url; do
        case "$abi" in arm64-v8a) who="most phones (64-bit)" ;; *) who="older or cheaper phones (32-bit)" ;; esac
        echo "| $file | $who | \`$sha\` |"
      done < "$work/apks"
      echo
      echo "Signing certificate SHA-256: \`$m_cert\` (check with \`apksigner verify --print-certs <file>\`)."
      echo
      echo "Built from the commit tagged \`$app_tag\`. To check an APK is that commit's code: \`bash android/build-env/build.sh --commit $m_commit\`, then \`apksigcopier compare <this APK> --unsigned <the one you built>\` (android/README.md, \"Reproducible builds\")."
    } > "$notes"
    assets=()
    : > "$signed/SHA256SUMS"
    while read -r abi file sha url; do
      printf '%s  %s\n' "$sha" "$file" >> "$signed/SHA256SUMS"
      assets+=("$signed/$file")
    done < "$work/apks"
    # Never Latest here: finish-release marks it Latest once the Setup and
    # the rest are on it, so releases/latest/download never 404s.
    flag=--latest=false; kind="a full release (Latest once finish-release has added the rest)"
    if [ "$is_prerelease" = 1 ]; then flag=--prerelease; kind="a pre-release"; fi
    say "publishing $tag on $REPO_SLUG at ${release_commit:0:12}, $kind…"
    gh release create "$tag" "${assets[@]}" "$signed/SHA256SUMS" --repo "$REPO_SLUG" --target "$release_commit" --verify-tag \
      --title "Domovoi $tag" --notes-file "$notes" "$flag" \
      || die "gh release create failed: run this script again; it carries on from the release commit"
  else
    say "$tag is already on $REPO_SLUG, so checking it"
  fi

  # The tag must be the release commit.
  git fetch --quiet origin "refs/tags/$tag:refs/tags/$tag" \
    || die "can't fetch the tag $tag from GitHub (a different tag $tag here? git tag -d $tag, then run again to check)"
  tagged="$(git rev-parse "$tag^{commit}")"
  [ "$tagged" = "$release_commit" ] || die "the tag $tag is $tagged, not the release commit $release_commit"

  say "checking the published files by their manifest URLs…"
  while read -r abi file sha url; do
    curl -fsSL --retry 3 -o "$work/$file" "$url" || die "can't download $url (run this script again to check once more)"
    [ "$(sha256 "$work/$file")" = "$sha" ] || die "$url is not the file that was signed"
  done < "$work/apks"
  rm -rf "$work"

  say "done: $tag is published at ${release_commit:0:12}, with the android/release.json naming its APKs."
  echo "Next: the Windows Setup (built from the tag, pinned to it), one SHA256SUMS, the notes and the release app-$version_name, on Windows:"
  echo "    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\\release\\finish-release.ps1 -Tag $tag"
}

# ─── carry on from a release commit ──────────────────────────────────────
if [ "$resume" = 1 ]; then
  version_name="$head_version"; version_code="$head_code"
  # The release the manifest at HEAD names (Domovoi's version when it was made).
  tag="$head_tag"
  is_prerelease="$prerelease"
  say "the Android app $version_name (versionCode $version_code), release $tag: HEAD ${commit:0:12} is its release commit (android/release.json on top of ${built_from:0:12}, which the APKs were built from), so this run carries on from there; nothing is built or signed again"
  # The first run's checks against the release before it, on what is committed.
  read -r prev_cert <<<"$(git show "$built_from:android/release.json" 2>/dev/null | release_fields - cert_sha256 || true)"
  prev_base="$(git show "$built_from:android/release.json" 2>/dev/null | released_base - || echo 0)"
  head_base="$(released_base android/release.json)"
  [ "$head_base" -gt "${prev_base:-0}" ] || die "android/release.json at HEAD names versionCode $head_base (its base), not above the last release's ($prev_base)"
  [ "${prev_cert:--}" = "-" ] || [ "$prev_cert" = "$head_cert" ] || die "android/release.json at HEAD names another key ($head_cert) than the last release's ($prev_cert)"
  exists=0
  if [ "$publish" = 1 ] && gh release view "$tag" --repo "$REPO_SLUG" >/dev/null 2>&1; then exists=1; fi
  if [ "$exists" = 0 ]; then
    "$python" -m domovoi.android_app check android/release.json "$signed" \
      || die "the signed APKs android/release.json pins are not in $signed (or have changed), so they can't be published from here: drop the release commit (git reset --keep HEAD~1), raise versionCode, and release again"
  fi
  if [ "$publish" = 0 ]; then
    say "not published (--no-publish). A real run pushes the release commit if GitHub lacks it, publishes $tag at it unless it exists, and checks the files."
    exit 0
  fi
  publish_release "$commit" "$built_from" "$exists"
  exit 0
fi

# ─── build ───────────────────────────────────────────────────────────────
out_unsigned="android/app/build/outputs/apk/release"
not_reproducible=0
if [ "$build" = 1 ]; then
  if [ "$have_docker" = 1 ] && [ "$container" = 1 ]; then
    # The reproducible build: this commit, clean, in the pinned image.
    say "building the release APKs (${ABIS[*]}) in the pinned Linux image (android/build-env)…"
    bash "$build_env" --commit "$commit" "${ABIS[@]}" || die "the build failed"
  elif [ "$container" = 1 ]; then
    die "Docker is not running (docker info fails, or its engine is not a Linux one): start Docker and run this again. The release APKs are built in the pinned Linux image, so they are the same bytes F-Droid and CI build; --no-container builds them with ./gradlew here instead (not reproducible)."
  else
    echo "release: WARNING: --no-container, so these APKs are built with ./gradlew here, NOT in the pinned Linux image. They will not match CI's or F-Droid's build of this commit (not reproducible)." >&2
    not_reproducible=1
    say "building the release APKs (${ABIS[*]})…"
    gradlew="./gradlew"; [ -f android/gradlew.bat ] && [ -n "${WINDIR:-}" ] && gradlew="./gradlew.bat"
    (cd android && "$gradlew" :app:assembleRelease -Pdomovoi.apkPerAbi "-Pdomovoi.abis=$(IFS=,; echo "${ABIS[*]}")") \
      || die "the build failed"
    printf '%s\n' "$commit" > "$out_unsigned/COMMIT"
  fi
fi

# The APKs must be this commit's: build.sh (and the ./gradlew build above,
# and release.yml's build-app job) write the commit they built to COMMIT
# beside them, so --skip-build never signs an older checkout's build.
[ -f "$out_unsigned/COMMIT" ] || die "no $out_unsigned/COMMIT: these APKs don't say which commit they were built from: build again (drop --skip-build)"
built_commit="$(tr -d '\r\n ' < "$out_unsigned/COMMIT")"
[ "$built_commit" = "$commit" ] || die "the APKs in $out_unsigned were built from $built_commit, not HEAD $commit: build again (drop --skip-build)"

# Each APK has its own versionCode, base*10 + its ABI's digit
# (android/app/build.gradle.kts; F-Droid's VercodeOperation needs them
# different); the manifest's version_code is the base*10 they share, the Play
# bundle's, which a phone on an older app compares.
abi_digit() { case "$1" in armeabi-v7a) echo 1 ;; arm64-v8a) echo 2 ;; *) echo x ;; esac; }
version_name=""; base_code=""; code_args=()
for abi in "${ABIS[@]}"; do
  apk="$out_unsigned/app-$abi-release-unsigned.apk"
  [ -f "$apk" ] || die "no $apk: build first (drop --skip-build)"
  badging="$("$aapt2" dump badging "$apk" 2>/dev/null)" || die "aapt2 can't read $apk"
  badging="${badging//$'\r'/}"
  pkg="$(printf '%s\n' "$badging" | sed -n "s/^package: name='\([^']*\)'.*/\1/p")"
  vc="$(printf '%s\n' "$badging" | sed -n "s/^package: .* versionCode='\([0-9]*\)'.*/\1/p")"
  vn="$(printf '%s\n' "$badging" | sed -n "s/^package: .* versionName='\([^']*\)'.*/\1/p")"
  native="$(printf '%s\n' "$badging" | sed -n "s/^native-code: //p")"
  [ "$pkg" = "$PACKAGE" ] || die "$apk is $pkg, not $PACKAGE"
  [ "$native" = "'$abi'" ] || die "$apk carries native code for $native, not '$abi' only"
  [ "${vc: -1}" = "$(abi_digit "$abi")" ] \
    || die "$apk has versionCode $vc, not base*10 + $(abi_digit "$abi") (android/app/build.gradle.kts gives each ABI its own code: was it built before that?)"
  b="${vc%?}"
  if [ -z "$version_name" ]; then version_name="$vn"; base_code="$b"; fi
  [ "$vn" = "$version_name" ] && [ "$b" = "$base_code" ] || die "the APKs disagree on their version"
  code_args+=(--apk-version-code "$abi=$vc")
done
version_code="${base_code}0"
# The release is Domovoi's: v + pyproject.toml's version in SemVer spelling
# (v1.2.1, v1.0.0-rc1; domovoi.android_app's release_tag), not the app's
# versionName (owner decision 2026-11-14). The manifest's tag and URLs name it.
tag="$("$python" -m domovoi.android_app tag pyproject.toml | tr -d '\r')" \
  || die "pyproject.toml names no X.Y.Z or X.Y.Z(a|b|rc)N version"
# A full release (finish-release marks it Latest), unless --prerelease (a release candidate too:
# the suffix says what it is, owner decision 2026-10-15).
is_prerelease="$prerelease"
say "the Android app $version_name (versionCode $base_code; each APK base*10 + its ABI's digit), commit ${commit:0:12}, published as Domovoi's release $tag"

# The base versionCode is YYMMDDNN (android/app/build.gradle.kts): the
# build's date and that day's number, one sequence for these APKs and the
# Play bundle (play-bundle.sh checks the same shape).
printf '%s\n' "$base_code" | grep -Eq '^[0-9]{2}(0[1-9]|1[0-2])(0[1-9]|[12][0-9]|3[01])(0[1-9]|[1-9][0-9])$' \
  || die "versionCode $base_code is not YYMMDDNN (the build's date and that day's number, e.g. 26101501): set it in android/app/build.gradle.kts, commit, and run again"

prev="$("$python" - <<'PY'
import json
try:
    rel = json.load(open("android/release.json", encoding="utf-8")).get("release") or {}
except (OSError, ValueError):
    rel = {}
print(rel.get("cert_sha256") or "-")
PY
)"
prev_cert="${prev//$'\r'/}"
prev_base="$(released_base android/release.json)"
[ "$base_code" -gt "$prev_base" ] || die "versionCode $base_code is not above the last release's ($prev_base): raise versionCode (YYMMDDNN: the build's date and that day's number) and versionName in android/app/build.gradle.kts, commit, and run again"
if [ "$publish" = 1 ]; then
  ! gh release view "$tag" --repo "$REPO_SLUG" >/dev/null 2>&1 || die "a release $tag already exists on $REPO_SLUG"
  remote_app="$(git ls-remote --tags origin "refs/tags/app-$version_name")" || die "git ls-remote origin failed"
  [ -z "$remote_app" ] || die "the app tag app-$version_name already exists on GitHub (a published tag never moves: raise versionName)"
  remote_tag="$(git ls-remote --tags origin "refs/tags/$tag")" || die "git ls-remote origin failed"
  [ -z "$remote_tag" ] || die "the tag $tag already exists on GitHub (a published tag never moves: raise the version)"
  ! git rev-parse --quiet --verify "refs/tags/$tag" >/dev/null \
    || die "this checkout has a tag $tag that GitHub doesn't: delete it (git tag -d $tag) and run again"
fi

# ─── sign ────────────────────────────────────────────────────────────────
if [ -z "$keystore" ]; then
  default="$HOME/domovoi-release.jks"
  read -r -p "Keystore file [$default]: " keystore </dev/tty || true
  keystore="${keystore:-$default}"
fi
keystore="${keystore/#\~/$HOME}"
[ -f "$keystore" ] || die "no keystore at $keystore (android/README.md says how to make one, once)"
case "$(cd "$(dirname "$keystore")" && pwd)/" in
  "$repo"/*) die "the keystore is inside the checkout: keep it outside (and backed up)" ;;
esac
if [ -z "$alias_name" ]; then
  read -r -p "Key alias [domovoi]: " alias_name </dev/tty || true
  alias_name="${alias_name:-domovoi}"
fi
# Passwords: from the terminal, echo off; from stdin when there is none
# (a scripted test run). Never on a command line, never in a file.
read_secret() {
  local prompt="$1" value=""
  if [ -r /dev/tty ] && [ -t 0 ]; then
    read -r -s -p "$prompt" value </dev/tty; echo >&2
  else
    IFS= read -r value || true
  fi
  printf '%s' "$value"
}
DOMOVOI_RELEASE_KS_PASS="$(read_secret 'Keystore password: ')"
DOMOVOI_RELEASE_KEY_PASS="$(read_secret 'Key password (Enter if the same): ')"
[ -n "$DOMOVOI_RELEASE_KEY_PASS" ] || DOMOVOI_RELEASE_KEY_PASS="$DOMOVOI_RELEASE_KS_PASS"
export DOMOVOI_RELEASE_KS_PASS DOMOVOI_RELEASE_KEY_PASS
trap 'unset DOMOVOI_RELEASE_KS_PASS DOMOVOI_RELEASE_KEY_PASS' EXIT

rm -rf "$signed"; mkdir -p "$signed"
for abi in "${ABIS[@]}"; do
  name="domovoi-$version_name-$abi.apk"
  say "signing $name…"
  if ! err="$("$java" -jar "$apksigner_jar" sign --ks "$keystore" --ks-key-alias "$alias_name" \
      --ks-pass env:DOMOVOI_RELEASE_KS_PASS --key-pass env:DOMOVOI_RELEASE_KEY_PASS \
      --v4-signing-enabled false --alignment-preserved --out "$signed/$name" "$out_unsigned/app-$abi-release-unsigned.apk" 2>&1)"; then
    show_tool_error "$err"
    die "signing $name failed (wrong password or alias?)"
  fi
done
unset DOMOVOI_RELEASE_KS_PASS DOMOVOI_RELEASE_KEY_PASS

# ─── check: apksigner, alignment, and the server's own check ─────────────
cert=""
for abi in "${ABIS[@]}"; do
  apk="$signed/domovoi-$version_name-$abi.apk"
  report="$("$java" -jar "$apksigner_jar" verify --verbose --print-certs --min-sdk-version 26 "$apk" 2>&1)" \
    || { show_tool_error "$report"; die "apksigner does not verify $apk"; }
  report="${report//$'\r'/}"
  printf '%s\n' "$report" | grep -q '^Verified using v2 scheme (APK Signature Scheme v2): true' \
    || die "$apk has no v2 signature (Android 8 needs it)"
  printf '%s\n' "$report" | grep -q '^Number of signers: 1$' || die "$apk must have exactly one signer"
  printf '%s\n' "$report" | grep -q '^Signer #1 key algorithm: RSA$' \
    || die "the release key must be an RSA key (what android/README.md makes): the server checks RSA signatures only"
  if printf '%s\n' "$report" | grep -q '^Signer #1 certificate DN: CN=Android Debug'; then
    die "$apk is signed with a debug key, not the release key"
  fi
  this="$(printf '%s\n' "$report" | sed -n 's/^Signer #1 certificate SHA-256 digest: \([0-9a-f]\{64\}\)$/\1/p')"
  [ -n "$this" ] || die "apksigner printed no certificate digest for $apk"
  [ -z "$cert" ] || [ "$cert" = "$this" ] || die "the two APKs are signed by different keys"
  cert="$this"
  "$zipalign" -c -P 16 4 "$apk" || die "$apk is not aligned for 16 KB pages"
done
if [ "$prev_cert" != "-" ] && [ "$prev_cert" != "$cert" ]; then
  die "this key ($cert) is not the last release's ($prev_cert): phones refuse an update signed by another key"
fi
say "signed by certificate SHA-256 $cert"

# The signature must copy onto the unsigned APK unchanged: what F-Droid does
# with its own build of this commit (apksigcopier, F-Droid's tool; GPL-3.0,
# run here only, never shipped). It fails if signing moved anything (an
# apksigner without --alignment-preserved re-pads the native libraries).
hostpath() { if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else printf '%s' "$1"; fi; }
winpath() { if command -v cygpath >/dev/null 2>&1; then cygpath -w "$1"; else printf '%s' "$1"; fi; }
copier=""; verify_cmd=""
if [ "$copy_check" = 0 ]; then
  echo "release: WARNING: --no-copy-check, so the check that this signature copies onto an unsigned build (what F-Droid does) was skipped." >&2
else
  if [ "$have_docker" = 1 ] && img="$(bash "$build_env" --commit "$commit" --image-only)" && [ -n "$img" ]; then
    copier=docker
  elif command -v apksigcopier >/dev/null 2>&1; then
    copier="$(command -v apksigcopier)"
    # apksigcopier runs `apksigner verify`; name it (the Windows SDK has only
    # apksigner.bat). It splits the command on spaces, so no path in it may
    # have one; on Windows it takes Windows paths.
    for candidate in "$bt/apksigner.bat" "$bt/apksigner"; do
      [ -f "$candidate" ] || continue
      [ "${candidate##*.}" = bat ] && candidate="$(winpath "$candidate")"
      case "$candidate" in *[[:space:]]*) continue ;; esac
      verify_cmd="$candidate verify"; break
    done
    if [ -z "$verify_cmd" ]; then
      j="$java"; jar="$apksigner_jar"
      if [ -n "${WINDIR:-}" ]; then j="$(winpath "$j")"; jar="$(winpath "$jar")"; fi
      case "$j $jar" in *[[:space:]]*[[:space:]]*) ;; *) verify_cmd="$j -jar $jar verify" ;; esac
    fi
    [ -n "$verify_cmd" ] || die "apksigcopier needs apksigner by a path without spaces (it splits its verify command on them): install the SDK or a JDK under one, or run with Docker"
  else
    die "apksigcopier compare (how F-Droid checks a release) can't run here: no Docker with a Linux engine, and no apksigcopier on PATH (python3 -m pip install apksigcopier==1.1.1). Start Docker, or install it, and run again; --no-copy-check skips the check."
  fi
  for abi in "${ABIS[@]}"; do
    name="domovoi-$version_name-$abi.apk"; unsigned_name="app-$abi-release-unsigned.apk"
    # Its own words go to the terminal either way (DOES NOT VERIFY, or why it couldn't run).
    if [ "$copier" = docker ]; then
      MSYS_NO_PATHCONV=1 docker run --rm --network none \
        --mount "type=bind,source=$(hostpath "$repo/$signed"),target=/signed,readonly" \
        --mount "type=bind,source=$(hostpath "$repo/$out_unsigned"),target=/unsigned,readonly" \
        "$img" apksigcopier compare "/signed/$name" --unsigned "/unsigned/$unsigned_name" \
        || die "apksigcopier compare refuses $name against $unsigned_name (its words above): if it says DOES NOT VERIFY, the signing moved something (apksigner without --alignment-preserved?)"
    else
      "$copier" compare --verify-cmd "$verify_cmd" "$signed/$name" --unsigned "$out_unsigned/$unsigned_name" \
        || die "apksigcopier compare refuses $name against $unsigned_name (its words above): if it says DOES NOT VERIFY, the signing moved something (apksigner without --alignment-preserved?)"
    fi
  done
  say "apksigcopier: each signature copies onto its unsigned APK unchanged"
fi

# The R8 mapping of the build these APKs came from (the release build is
# minified: android/app/build.gradle.kts): what turns a stack trace from them
# back into class and method names (R8's retrace). Kept beside the signed
# files for the release's records; not attached to the GitHub release (a
# household has no use for it, and the same commit builds the same mapping).
mapping="android/app/build/outputs/mapping/release/mapping.txt"
[ -f "$mapping" ] || die "no $mapping: the release build writes it (build again: drop --skip-build)"
cp "$mapping" "$signed/domovoi-$version_name-mapping.txt"
say "kept the R8 mapping as $signed/domovoi-$version_name-mapping.txt"

staged="$signed/release.json"
"$python" -m domovoi.android_app write "$staged" "$signed" --version-name "$version_name" \
  --version-code "$version_code" --cert "$cert" --commit "$commit" --published "$(date -u +%Y-%m-%d)" --tag "$tag" \
  "${code_args[@]}" >/dev/null \
  || die "writing the manifest failed"
"$python" -m domovoi.android_app check "$staged" "$signed" || die "the server's own check refuses these APKs"

if [ "$not_reproducible" = 1 ]; then
  echo "release: WARNING: built with ./gradlew here, not in the pinned Linux image: F-Droid's build of this commit will not match these APKs." >&2
fi
if [ "$publish" = 0 ]; then
  kind="a full release (Latest once finish-release has added the rest)"; [ "$is_prerelease" = 1 ] && kind="a pre-release"
  say "not published (--no-publish). Signed APKs, SHA256SUMS and the manifest it would commit: $signed/"
  say "A real run commits that manifest (android: release $version_name), pushes it, and publishes $tag at that commit as $kind."
  exit 0
fi

# ─── publish: commit the manifest on the build commit, push, tag it ──────
# The release commit is made with git's plumbing on the build commit itself,
# and HEAD moves to it only if HEAD is still the build commit: a commit made
# in this checkout meanwhile (another terminal, an agent) is refused, never
# released on top of.
blob="$(git hash-object -w -- "$staged")" || die "git hash-object failed"
index="$repo/$signed/release.index"
rm -f "$index"
tree="$(GIT_INDEX_FILE="$index" git read-tree "$commit" \
  && GIT_INDEX_FILE="$index" git update-index --add --cacheinfo "100644,$blob,android/release.json" \
  && GIT_INDEX_FILE="$index" git write-tree)" || { rm -f "$index"; die "making the release commit failed"; }
rm -f "$index"
release_commit="$(git commit-tree "$tree" -p "$commit" -m "android: release $version_name")" \
  || die "git commit-tree failed"
if ! git update-ref -m "release: android/release.json for $version_name" HEAD "$release_commit" "$commit"; then
  die "HEAD moved while the release was being made (it is $(git rev-parse --short=12 HEAD) now; the APKs are built from ${commit:0:12}): nothing was committed or pushed. Look at that commit, then release again from a clean checkout of the branch's tip"
fi
# The working tree and the index follow HEAD for that one file.
cp "$staged" android/release.json
git reset --quiet -- android/release.json
say "committed android/release.json as ${release_commit:0:12} (android: release $version_name) on ${commit:0:12}: the tag goes there"
publish_release "$release_commit" "$commit" 0
