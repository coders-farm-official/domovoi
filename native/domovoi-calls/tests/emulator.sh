#!/usr/bin/env bash
# The interop test with the Android build, on an emulator (or a phone) adb
# reaches: the phone's side runs there, the house's helper code on this
# computer, which an emulator reaches at 10.0.2.2 through its NAT (so the
# punch goes through a real NAT, and STUN answers with its mapping).
#
#   bash native/domovoi-calls/tests/emulator.sh [--jni APK CLASSES] [interop.sh arguments]
#
# Default: tests/dc_peer.c, built with the NDK for the device's ABI and
# linked against build-android.sh's libdomovoi_calls.so for it. --jni: the
# app's own binding instead: tests/android/JniPeer.java over the debug APK's
# NativeCalls and the libdomovoi_calls.so the APK packages (build the APK
# with -Pdomovoi.calls.fromSource; CLASSES is
# android/app/build/tmp/kotlin-classes/debug, which JniPeer compiles
# against), run with app_process.
#
# Needs adb (ANDROID_HOME or ~/Library/Android/sdk), NDK r29, and for --jni
# javac and the SDK's build-tools (d8) and android-36 platform.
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
adb=$sdk/platform-tools/adb
die() { echo "emulator.sh: $*" >&2; exit 1; }
apk= classes=
if [ "${1:-}" = --jni ]; then
  apk=$(hp "$(cd "$(dirname "$2")" && pwd -P)/$(basename "$2")")
  classes=$(hp "$(cd "$3" && pwd -P)")
  shift 3
fi
abi=$("$adb" shell getprop ro.product.cpu.abi | tr -d '\r')
[ -n "$abi" ] || die "no device (adb devices)"
work=$(hp "$(mktemp -d)")
trap 'rm -rf "$work"' EXIT
dest=/data/local/tmp/domovoi-calls
"$adb" shell "rm -rf $dest && mkdir -p $dest" >/dev/null
if [ -z "$apk" ]; then
  case $abi in
    arm64-v8a) triple=aarch64-linux-android ;;
    armeabi-v7a) triple=armv7a-linux-androideabi ;;
    x86_64) triple=x86_64-linux-android ;;
    x86) triple=i686-linux-android ;;
    *) die "unknown ABI $abi" ;;
  esac
  lib=$here/target/android/jniLibs/$abi/libdomovoi_calls.so
  [ -f "$lib" ] || die "no $lib: run build-android.sh"
  ndk=${ANDROID_NDK_HOME:-$sdk/ndk/29.0.14206865}
  host=$([ "$(uname -s)" = Darwin ] && echo darwin-x86_64 || echo linux-x86_64)
  [ -z "$windows" ] || host=windows-x86_64
  "$ndk/toolchains/llvm/prebuilt/$host/bin/clang" --target="${triple}26" -O2 -fPIE -pie -I"$here/include" \
    "$here/tests/dc_peer.c" -L"$(dirname "$lib")" -ldomovoi_calls -lm -o "$work/dc-peer"
  "$adb" push "$work/dc-peer" "$lib" "$dest/" >/dev/null
  "$adb" shell chmod 755 "$dest/dc-peer"
  run="LD_LIBRARY_PATH=. ./dc-peer"
else
  bt=$(ls -d "$sdk"/build-tools/* | LC_ALL=C sort | tail -1)
  mkdir -p "$work/classes" "$work/lib"
  javac --release 17 -nowarn -cp "$classes" -d "$work/classes" "$here/tests/android/JniPeer.java" 2>/dev/null
  "$bt/d8${windows:+.bat}" --min-api 26 --lib "$sdk/platforms/android-36/android.jar" --classpath "$classes" --output "$work" "$work/classes/JniPeer.class"
  (cd "$work/lib" && unzip -q -o "$apk" "lib/$abi/libdomovoi_calls.so") || die "$apk carries no libdomovoi_calls.so for $abi"
  "$adb" push "$work/classes.dex" "$dest/jnipeer.dex" >/dev/null
  "$adb" push "$apk" "$dest/app.apk" >/dev/null
  "$adb" push "$work/lib/lib/$abi/libdomovoi_calls.so" "$dest/" >/dev/null
  run="CLASSPATH=$dest/jnipeer.dex:$dest/app.apk app_process -Djava.library.path=$dest /system/bin JniPeer"
  export INTEROP_JNI=1
fi
cat > "$work/peer.sh" <<PEER
#!/bin/sh
exec "$adb" shell "cd $dest && DC_PEER_HOUSE=10.0.2.2 \${DC_PEER_KIND:+DC_PEER_KIND=\$DC_PEER_KIND} $run \$*"
PEER
chmod +x "$work/peer.sh"
# Windows can't start a .sh by itself: interop.js runs it with this shell.
[ -z "$windows" ] || export INTEROP_SH="$(cygpath -m "$BASH")"
INTEROP_NAT=1 bash "$here/tests/interop.sh" --peer "$work/peer.sh" "$@"
