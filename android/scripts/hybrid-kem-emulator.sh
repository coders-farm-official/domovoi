#!/usr/bin/env bash
# The real JNI ML-KEM path (DAC2), on an Android emulator: boots the AVD,
# runs HybridKemEmulatorMain (src/test/.../HybridKemEmulatorMain.kt) with
# app_process against the libdomovoi_tor.so inside the debug APK (the bytes
# that ship, held to android/native/domovoi-tor/SHA256SUMS by the build), and
# shuts the emulator down.
#
# Instead of a local build: APK=<app-debug.apk> CLASSES=<folder> with CI's
# artifacts domovoi-debug-apk and domovoi-debug-test-classes (the folder that
# holds kotlin-classes/debug and kotlin-classes/debugUnitTest).
#
#   cd android && ./gradlew assembleDebug compileDebugUnitTestKotlin
#   bash scripts/hybrid-kem-emulator.sh [AVD-name]        (default: the first AVD)
#   bash scripts/hybrid-kem-emulator.sh --phone SERIAL    (a real, USB-attached phone)
#
# --phone SERIAL: runs on that one device instead of an emulator. Every adb call
# is `adb -s SERIAL`; nothing is installed or uninstalled, no emulator is started
# or killed, no root is used. It pushes only into its own folder under
# /data/local/tmp and removes it at the end. SERIAL is required (never "the
# first device"). Both modes also push the two known-answer vector files and
# print the SHA-256 of the libdomovoi_tor.so that was loaded.
#
# Needs the Android SDK (ANDROID_HOME or ~/Library/Android/sdk): build-tools
# (d8), and an arm64 or x86_64 AVD for the emulator mode; javac not needed.
# Without --phone it runs on an emulator only (it refuses a device that isn't
# one); a real phone only ever by --phone SERIAL.
set -euo pipefail
# Windows (Git Bash): the SDK's tools are Windows programs. Host paths are
# handed to them as C:/ paths (hp), and Git Bash's own rewriting is off, so it
# leaves the device's /data/... paths alone.
windows=
case $(uname -s) in MINGW* | MSYS*) windows=1; export MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*' ;; esac
hp() { if [ -n "$windows" ]; then cygpath -m "$1"; else printf '%s' "$1"; fi; }
here=$(hp "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)")
sdk=${ANDROID_HOME:-$HOME/Library/Android/sdk}
[ -z "$windows" ] || sdk=$(hp "${ANDROID_HOME:-$LOCALAPPDATA/Android/Sdk}")
d8=d8${windows:+.bat}
adb=$sdk/platform-tools/adb
phone=
if [ "${1:-}" = "--phone" ]; then
  phone=${2:-}
  [ -n "$phone" ] && [ "${phone#-}" = "$phone" ] || { echo "--phone needs a device SERIAL (see: adb devices)" >&2; exit 2; }
  [ $# -eq 2 ] || { echo "usage: $0 --phone SERIAL" >&2; exit 2; }
  avd=
else
  avd=${1:-$("$sdk/emulator/emulator" -list-avds | head -1 | tr -d '\r')}
  [ -n "$avd" ] || { echo "no AVD" >&2; exit 1; }
fi
# Every adb call goes through this: the one phone, or the emulator.
if [ -n "$phone" ]; then dev=(-s "$phone"); else dev=(-e); fi
apk=$(hp "${APK:-$here/app/build/outputs/apk/debug/app-debug.apk}")
classes=$(hp "${CLASSES:-$here/app/build/tmp}")
tests=$classes/kotlin-classes/debugUnitTest
main=$classes/kotlin-classes/debug
repo=$(hp "$(cd "$here/.." && pwd -P)")
kat=$repo/native/domovoi-tor/testdata/mlkem768_vectors.json
hyb=$repo/domovoi/tests/vectors/pq_hybrid.json
[ -f "$kat" ] && [ -f "$hyb" ] || { echo "missing vector files: $kat $hyb" >&2; exit 1; }
[ -f "$apk" ] && [ -d "$tests" ] && [ -d "$main" ] || { echo "build first: ./gradlew assembleDebug compileDebugUnitTestKotlin" >&2; exit 1; }
work=$(hp "$(mktemp -d)")
emu_pid=
dest=/data/local/tmp/domovoi-hybrid-kem
[ -z "$phone" ] || dest=/data/local/tmp/domovoi-hybrid-kem-$$-$RANDOM
cleanup() {
  if [ -n "$phone" ]; then
    # The phone: remove only our own folder. No emulator command, nothing else touched.
    case "$dest" in /data/local/tmp/domovoi-hybrid-kem-?*) "$adb" -s "$phone" shell "rm -rf $dest" >/dev/null 2>&1 || true ;; esac
  else
    "$adb" -e emu kill >/dev/null 2>&1 || true
    [ -n "$emu_pid" ] && { for _ in $(seq 1 30); do kill -0 "$emu_pid" 2>/dev/null || break; sleep 1; done; kill "$emu_pid" 2>/dev/null || true; }
  fi
  rm -rf "$work"
}
trap cleanup EXIT
if [ -n "$phone" ]; then
  "$adb" -s "$phone" get-state >/dev/null 2>&1 || { echo "no device $phone (adb devices)" >&2; exit 1; }
  [ "$("$adb" -s "$phone" shell getprop sys.boot_completed | tr -d '\r')" = 1 ] || { echo "$phone hasn't finished booting" >&2; exit 1; }
else
  "$sdk/emulator/emulator" -avd "$avd" -no-window -no-audio -no-snapshot -no-boot-anim -no-metrics >"$work/emulator.log" 2>&1 &
  emu_pid=$!
  "$adb" wait-for-device
  for _ in $(seq 1 180); do
    [ "$("$adb" -e shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = 1 ] && break
    sleep 2
  done
  [ "$("$adb" -e shell getprop sys.boot_completed | tr -d '\r')" = 1 ] || { echo "the emulator didn't boot" >&2; exit 1; }
  [ "$("$adb" -e shell getprop ro.kernel.qemu | tr -d '\r')" = 1 ] || { echo "not an emulator" >&2; exit 1; }
fi
abi=$("$adb" "${dev[@]}" shell getprop ro.product.cpu.abi | tr -d '\r')
# The library from the APK itself: what ships, not a build folder's copy.
unzip -q -o "$apk" "lib/$abi/libdomovoi_tor.so" -d "$work" || { echo "the APK has no lib/$abi/libdomovoi_tor.so" >&2; exit 1; }
lib=$work/lib/$abi/libdomovoi_tor.so
sha() { if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1; }
echo "libdomovoi_tor.so in the APK ($abi): $(sha "$lib")"
bt=$(ls -d "$sdk"/build-tools/* | LC_ALL=C sort | tail -1)
platform=$(ls -d "$sdk"/platforms/android-* | LC_ALL=C sort | tail -1)
"$bt/$d8" --min-api 26 --lib "$platform/android.jar" --classpath "$main" --output "$work" \
  $(find "$tests/com/domovoi/app/away" -maxdepth 1 \( -name 'HybridKemEmulatorMain*.class' -o -name 'FakeHouse*.class' -o -name 'TestKem*.class' \)) 2>"$work/d8.log" || { cat "$work/d8.log"; exit 1; }
"$adb" "${dev[@]}" shell "rm -rf $dest && mkdir -p $dest" >/dev/null
"$adb" "${dev[@]}" push "$work/classes.dex" "$dest/tests.dex" >/dev/null
"$adb" "${dev[@]}" push "$apk" "$dest/app.apk" >/dev/null
"$adb" "${dev[@]}" push "$lib" "$dest/" >/dev/null
"$adb" "${dev[@]}" push "$kat" "$dest/mlkem768_vectors.json" >/dev/null
"$adb" "${dev[@]}" push "$hyb" "$dest/pq_hybrid.json" >/dev/null
echo "device: $("$adb" "${dev[@]}" shell getprop ro.product.model | tr -d '\r') abi $abi api $("$adb" "${dev[@]}" shell getprop ro.build.version.sdk | tr -d '\r') (${phone:+phone $phone}${avd:+AVD $avd})"
"$adb" "${dev[@]}" shell "cd $dest && CLASSPATH=$dest/tests.dex:$dest/app.apk app_process -Djava.library.path=$dest /system/bin com.domovoi.app.away.HybridKemEmulatorMain $dest/mlkem768_vectors.json $dest/pq_hybrid.json" | tee "$work/out.txt"
grep -q '"ok":true' "$work/out.txt"
# The three must be one file: the library in the APK, the one the process
# loaded, and the repository's SHA256SUMS line for this ABI.
in_apk=$(sha "$lib")
loaded=$(sed -n 's/^libdomovoi_tor\.so sha256: \([0-9a-f]\{64\}\) .*/\1/p' "$work/out.txt" | tr -d '\r' | head -1)
recorded=$(awk -v f="jniLibs/$abi/libdomovoi_tor.so" '$2 == f { print $1 }' "$repo/android/native/domovoi-tor/SHA256SUMS")
echo "libdomovoi_tor.so ($abi): APK $in_apk, loaded ${loaded:-?}, SHA256SUMS ${recorded:-?}"
[ -n "$loaded" ] && [ "$in_apk" = "$loaded" ] && [ "$in_apk" = "$recorded" ] \
  || { echo "the APK's, the loaded and the recorded libdomovoi_tor.so are not one file" >&2; exit 1; }
echo "ok: one library (APK = loaded = SHA256SUMS)"
