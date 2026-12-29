# shellcheck shell=bash
# The pinned sources of libdomovoi_calls and how each is compiled, shared by
# build-host.sh, build-android.sh and build-ios.sh (sourced, never run).
#
# Every source is a git submodule of the repository under third_party/, at
# exactly the commit below (domovoi/tests/test_calls_native_pins.py holds
# them together with the gitlinks). A build checks each: at the pin, with no
# changed or added file, and no deleted source file (dc_local_changes;
# F-Droid deletes files the build never reads). A checkout without the submodules (`git submodule update
# --init native/domovoi-calls` fetches them) gets each one cloned at its pin
# into target/sources/ instead, unless DC_NO_FETCH=1 (F-Droid: the
# submodules are there).
#
# The versions are the house's: libudx is the commit udx-native 1.22.2 (the
# helper's package-lock.json) builds, libuv the release that libudx commit
# asks for, libsodium the commit sodium-native 5.2.2 builds, and libopus the
# release the helper's own codec is (scripts/dev/fh_direct_opus.sh; the git
# tag's celt/, silk/, src/ and include/ files are byte for byte the release
# tarball's, SHA-256 65c1d2f7...a7ce1, which that script pins).
#
# No CMake: each library's own source list (its CMakeLists or .mk files at
# the pin) is written out below, compiled with fixed flags, in a fixed
# order, so a build anywhere with the pinned compiler gives the same bytes.

DC_VERSION=1.0.2

#   name | repository | commit | what it is
DC_PINS=(
  "libsodium|https://github.com/jedisct1/libsodium|79a59b7a0ace344ccf02e82e8609c88974e76a3b|libsodium 1.0.21 (ISC), the commit sodium-native 5.2.2 builds"
  "opus|https://github.com/xiph/opus|ddbe48383984d56acd9e1ab6a090c54ca6b735a6|libopus 1.5.2 (BSD-3-Clause), tag v1.5.2"
  "libuv|https://github.com/libuv/libuv|5152db2cbfeb5582e9c27c5ea1dba2cd9e10759b|libuv 1.51.0 (MIT), tag v1.51.0"
  "libudx|https://github.com/holepunchto/libudx|040a316f300aa47ed5223de53eea91d90d00748b|libudx (Apache-2.0), the commit udx-native 1.22.2 builds"
)

# The one change to a pinned source (Apple builds only; Android and the Linux
# test host compile libuv untouched): libuv's Darwin UDP code batches
# datagrams with sendmsg_x and recvmsg_x, undeclared Apple system calls
# (libuv declares them itself, src/unix/darwin-syscalls.h) that App Review's
# scanners can flag as private API. patches/libuv-darwin-no-sendmsg_x.patch
# takes __APPLE__ out of libuv's sendmmsg/recvmmsg conditions in
# src/unix/udp.c, so Apple sends with sendmsg, one datagram at a time, as
# libuv does on every platform without sendmmsg, and never batch-receives
# (libudx never asks for UV_UDP_RECVMMSG; its reads were always recvmsg).
# dc_compile applies the patch to a copy of udp.c, never to the submodule,
# and stops unless the file before and after is exactly the one pinned here.
DC_UDP_C_PRISTINE=c4a3559d61e350d492b38089042407e836fa71ca   # git blob id of libuv 1.51.0 src/unix/udp.c
DC_UDP_C_PATCHED=071b095d72c6bcd5fb259eb110f8517e497eba32    # ...and of the file once the patch is applied
DC_UDP_PATCH=patches/libuv-darwin-no-sendmsg_x.patch

dc_die() {
  echo "domovoi-calls: $*" >&2
  exit 1
}

# dc_source_line HERE [strict]: the BUILD-INFO line naming the source this
# build came from: the repository commit and the git tree hashes of src/ and
# include/, the only Domovoi files compiled in (R8-SUPPLY-2). Anyone can
# check out that commit, run the build, and compare the SHA-256s. strict
# (--install): src/ or include/ with changes not in that commit stops the
# build, since the line would name source it wasn't built from.
dc_source_line() {
  local here=$1 strict=${2:-} root commit src inc dirty=""
  if ! root=$(git -C "$here" rev-parse --show-toplevel 2>/dev/null); then
    [ "$strict" = strict ] && dc_die "--install needs a git checkout, to record the source commit in BUILD-INFO.txt"
    echo "source: domovoi-calls $DC_VERSION, not built from a git checkout"
    return
  fi
  commit=$(git -C "$root" rev-parse HEAD)
  src=$(git -C "$root" rev-parse HEAD:native/domovoi-calls/src)
  inc=$(git -C "$root" rev-parse HEAD:native/domovoi-calls/include)
  if [ -n "$(git -C "$root" status --porcelain -- native/domovoi-calls/src native/domovoi-calls/include)" ]; then
    [ "$strict" = strict ] && dc_die "native/domovoi-calls/src or include has changes not in commit $commit: commit them first, so BUILD-INFO.txt names the source"
    dirty=", with local changes not in that commit"
  fi
  echo "source: domovoi-calls at commit $commit (native/domovoi-calls/src tree $src, include tree $inc$dirty)"
}

# dc_local_changes DIR: the first change in the submodule that could change
# what is built, or nothing. Deleting a file the compiler never reads is not
# one (F-Droid's recipe removes unused files); deleting a source, header or
# source list is, and so is every other change.
dc_local_changes() {
  local dir=$1 entry status
  status=$(mktemp) || dc_die "no temporary file"
  git -C "$dir" status --porcelain -z --no-renames --untracked-files=no >"$status" \
    || { rm -f "$status"; dc_die "git status failed in $dir"; }
  while IFS= read -r -d '' entry; do
    case ${entry:0:2} in
      " D" | "D ")
        case ${entry:3} in
          *.c | *.h | *.cc | *.cpp | *.hpp | *.inc | *.inl | *.def | *.S | *.s | *.asm | *.mk) ;;
          *) continue ;;
        esac ;;
    esac
    echo "$entry"
    break
  done <"$status"
  rm -f "$status"
}

# dc_sources HERE: sets DC_SRC_<name> for each pin, checked.
dc_sources() {
  local here=$1 spec name url commit desc dir var head changed
  for spec in "${DC_PINS[@]}"; do
    IFS='|' read -r name url commit desc <<<"$spec"
    var=DC_SRC_$(echo "$name" | tr '[:lower:]' '[:upper:]')
    dir=$here/third_party/$name
    if [ -n "$(ls -A "$dir" 2>/dev/null)" ]; then
      git -C "$dir" rev-parse --git-dir >/dev/null 2>&1 \
        || dc_die "$name: $dir has files but is no git checkout, so its commit can't be checked"
      head=$(git -C "$dir" rev-parse HEAD)
      [ "$head" = "$commit" ] \
        || dc_die "$name: the submodule at $dir is at $head, not the pinned $commit (git submodule update --init native/domovoi-calls)"
      changed=$(dc_local_changes "$dir") || exit 1
      [ -z "$changed" ] \
        || dc_die "$name: the submodule at $dir has local changes ($changed)"
      # libsodium's sources are whatever .c files are there (dc_list): a
      # file git doesn't know would be compiled in.
      if [ "$name" = libsodium ]; then
        changed=$(git -C "$dir" ls-files --others -- 'src/libsodium/*.c') \
          || dc_die "$name: git ls-files failed in $dir"
        [ -z "$changed" ] \
          || dc_die "$name: the submodule at $dir has added source files ($changed)"
      fi
    else
      [ "${DC_NO_FETCH:-0}" = 1 ] && dc_die "$name: no source (git submodule update --init native/domovoi-calls)"
      dir=$here/target/sources/$name
      if [ "$(git -C "$dir" rev-parse HEAD 2>/dev/null)" != "$commit" ]; then
        rm -rf "$dir"
        mkdir -p "$dir"
        git -C "$dir" init -q
        git -C "$dir" fetch -q --depth 1 "$url" "$commit"
        git -C "$dir" -c advice.detachedHead=false checkout -q FETCH_HEAD
      fi
      [ "$(git -C "$dir" rev-parse HEAD)" = "$commit" ] || dc_die "$name: couldn't fetch $commit"
    fi
    printf -v "$var" '%s' "$dir"
  done
}

# A make variable's .c files from one of libopus's .mk lists.
_dc_mk() {
  sed -n "/^$2 = \\\\\$/,/^\$/p" "$1" | grep '\.c' | tr -d ' \t\\'
}

# dc_list PLATFORM: "group path" lines (group: sodium, opus, uv, udx, dc),
# PLATFORM android, ios, macos or linux (the last two: tests).
dc_list() {
  local platform=$1 f
  (cd "$DC_SRC_LIBSODIUM" && find src/libsodium -name '*.c' | LC_ALL=C sort) | sed 's/^/sodium /'
  for f in $(_dc_mk "$DC_SRC_OPUS/celt_sources.mk" CELT_SOURCES) \
    $(_dc_mk "$DC_SRC_OPUS/silk_sources.mk" SILK_SOURCES) \
    $(_dc_mk "$DC_SRC_OPUS/silk_sources.mk" SILK_SOURCES_FLOAT) \
    $(_dc_mk "$DC_SRC_OPUS/opus_sources.mk" OPUS_SOURCES) \
    $(_dc_mk "$DC_SRC_OPUS/opus_sources.mk" OPUS_SOURCES_FLOAT); do
    echo "opus $f"
  done
  # libuv's CMakeLists.txt: the common and unix sources, then Android's
  # (as Linux, plus getentropy) or Apple's.
  for f in fs-poll idna inet random strscpy strtok thread-common threadpool timer uv-common \
    uv-data-getter-setters version unix/async unix/core unix/dl unix/fs unix/getaddrinfo \
    unix/getnameinfo unix/loop-watcher unix/loop unix/pipe unix/poll unix/process \
    unix/random-devurandom unix/signal unix/stream unix/tcp unix/thread unix/tty unix/udp unix/proctitle; do
    echo "uv src/$f.c"
  done
  case $platform in
    android)
      for f in linux procfs-exepath random-getentropy random-getrandom random-sysctl-linux; do echo "uv src/unix/$f.c"; done ;;
    linux)
      for f in linux procfs-exepath random-getrandom random-sysctl-linux; do echo "uv src/unix/$f.c"; done ;;
    ios | macos)
      for f in bsd-ifaddrs kqueue random-getentropy darwin-proctitle darwin fsevents; do echo "uv src/unix/$f.c"; done ;;
    *) dc_die "unknown platform $platform" ;;
  esac
  for f in cirbuf endian queue udx udx_rate udx_sack_tree udx_stream_table win_filter win_filter_f64 udx_bbr io_posix; do
    echo "udx src/$f.c"
  done
  for f in dc_crypto dc_link dc_call dc_opus; do echo "dc src/$f.c"; done
  [ "$platform" = android ] && echo "dc src/dc_jni.c"
  return 0
}

# dc_cflags GROUP PLATFORM ARCH GEN: the group's flags (after the common ones).
# ARCH: arm64, armv7, x86_64, x86. GEN: the build's generated headers.
dc_cflags() {
  local group=$1 platform=$2 arch=$3 gen=$4
  case $group in
    sodium)
      echo "-I$DC_SRC_LIBSODIUM/src/libsodium/include/sodium -I$gen/include/sodium -I$gen/include -I$DC_SRC_LIBSODIUM/src/libsodium/include"
      echo "-fno-strict-aliasing -fwrapv -flax-vector-conversions -Wno-everything"
      # sodium-native 5.2.2's CMakeLists.txt, without its x86-64 assembly
      echo "-DSODIUM_STATIC=1 -D_GNU_SOURCE=1 -DCONFIGURED=1 -DHAVE_ATOMIC_OPS=1 -DHAVE_C11_MEMORY_FENCES=1"
      echo "-DHAVE_GCC_MEMORY_FENCES=1 -DHAVE_INLINE_ASM=1 -DHAVE_INTTYPES_H=1 -DHAVE_STDINT_H=1 -DNATIVE_LITTLE_ENDIAN=1"
      echo "-DTLS=_Thread_local -DHAVE_CLOCK_GETTIME=1 -DHAVE_GETPID=1 -DHAVE_MADVISE=1 -DHAVE_MLOCK=1 -DHAVE_MMAP=1"
      echo "-DHAVE_MPROTECT=1 -DHAVE_NANOSLEEP=1 -DHAVE_POSIX_MEMALIGN=1 -DHAVE_PTHREAD=1 -DHAVE_RAISE=1 -DHAVE_SYSCONF=1"
      echo "-DHAVE_SYS_MMAN_H=1 -DHAVE_SYS_PARAM_H=1 -DHAVE_WEAK_SYMBOLS=1 -DHAVE_CATCHABLE_ABRT=1 -DHAVE_CATCHABLE_SEGV=1"
      case $platform in
        ios | macos)
          echo "-DHAVE_ARC4RANDOM=1 -DHAVE_ARC4RANDOM_BUF=1 -DHAVE_SAFE_ARC4RANDOM=1 -DHAVE_MEMSET_S=1 -DHAVE_PTHREAD_PRIO_INHERIT=1" ;;
        android | linux)
          echo "-DHAVE_PTHREAD_PRIO_INHERIT=1" ;;
      esac
      case $arch in
        arm64) echo "-DHAVE_TI_MODE=1 -DHAVE_ARMCRYPTO=1" ;;
        x86_64)
          echo "-DHAVE_TI_MODE=1 -DHAVE_CPUID=1 -DHAVE_RDRAND=1 -DHAVE_EMMINTRIN_H=1 -DHAVE_PMMINTRIN_H=1 -DHAVE_TMMINTRIN_H=1"
          echo "-DHAVE_SMMINTRIN_H=1 -DHAVE_WMMINTRIN_H=1 -DHAVE_AVXINTRIN_H=1 -DHAVE_AVX2INTRIN_H=1 -DHAVE_AVX512FINTRIN_H=1" ;;
      esac ;;
    opus)
      # The house's build (fh_direct_opus.sh): float, no intrinsics, no DNN
      # (no DRED, OSCE or deep PLC), hardening on (CMake's default).
      echo "-I$DC_SRC_OPUS/include -I$DC_SRC_OPUS/celt -I$DC_SRC_OPUS/silk -I$DC_SRC_OPUS/silk/float -I$DC_SRC_OPUS/src"
      echo "-DOPUS_BUILD -DVAR_ARRAYS -DENABLE_HARDENING -DHAVE_LRINT -DHAVE_LRINTF -DPACKAGE_VERSION=\\\"1.5.2\\\" -Wno-everything" ;;
    uv)
      echo "-I$DC_SRC_LIBUV/include -I$DC_SRC_LIBUV/src -D_FILE_OFFSET_BITS=64 -D_LARGEFILE_SOURCE -Wno-everything"
      case $platform in
        android) echo "-D_GNU_SOURCE" ;;
        linux) echo "-D_GNU_SOURCE -D_POSIX_C_SOURCE=200112" ;;
        ios | macos) echo "-D_DARWIN_UNLIMITED_SELECT=1 -D_DARWIN_USE_64_BIT_INODE=1" ;;
      esac ;;
    udx)
      echo "-std=gnu11 -I$DC_SRC_LIBUDX/include -I$DC_SRC_LIBUV/include -Wno-everything"
      case $platform in android | linux) echo "-D_GNU_SOURCE" ;; esac
      ;;
    dc)
      echo "-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter -Iinclude -Isrc"
      echo "-I$DC_SRC_LIBSODIUM/src/libsodium/include -I$DC_SRC_LIBSODIUM/src/libsodium/include/sodium -I$gen/include -I$DC_SRC_OPUS/include"
      echo "-I$DC_SRC_LIBUV/include -I$DC_SRC_LIBUDX/include -DSODIUM_STATIC=1"
      echo "-DDC_LIBUDX_COMMIT=\\\"$(echo "${DC_PINS[3]}" | cut -d'|' -f3 | cut -c1-7)\\\"" ;;
  esac
}

# dc_patch_udp HERE OUT: OUT/patched/src/unix/udp.c, libuv's udp.c with
# DC_UDP_PATCH applied (an Apple build's copy), checked before and after.
dc_patch_udp() {
  local here=$1 out=$2 d=$2/patched/src/unix
  [ "$(git hash-object "$DC_SRC_LIBUV/src/unix/udp.c")" = "$DC_UDP_C_PRISTINE" ] \
    || dc_die "libuv's src/unix/udp.c isn't the pinned file $DC_UDP_C_PRISTINE: the patch is for libuv 1.51.0"
  rm -rf "$out/patched"
  mkdir -p "$d"
  cp "$DC_SRC_LIBUV/src/unix/udp.c" "$d/udp.c"
  patch -s -p1 -d "$out/patched" < "$here/$DC_UDP_PATCH" >/dev/null || dc_die "$DC_UDP_PATCH doesn't apply"
  rm -f "$d"/udp.c.orig "$d"/udp.c.rej
  [ "$(git hash-object "$d/udp.c")" = "$DC_UDP_C_PATCHED" ] \
    || dc_die "$DC_UDP_PATCH gave a different udp.c than the pinned $DC_UDP_C_PATCHED"
  ! grep -q 'sendmsg_x\|recvmsg_x' "$d/udp.c" || dc_die "the patched udp.c still names sendmsg_x or recvmsg_x"
}

# dc_compile HERE OUT PLATFORM ARCH CC CFLAGS...: every source into OUT/obj/,
# in parallel, through a generated Makefile; lists the objects, in order, in
# OUT/objects.txt.
dc_compile() {
  local here=$1 out=$2 platform=$3 arch=$4 cc=$5
  shift 5
  local common="$*" gen=$out/gen group path obj src mk jobs
  mkdir -p "$out/obj" "$gen/include/sodium"
  # libsodium's version.h, as sodium-native writes it (builds/msvc/version.h)
  cp "$DC_SRC_LIBSODIUM/builds/msvc/version.h" "$gen/include/sodium/version.h"
  mk=$out/build.mk
  : >"$mk"
  : >"$out/objects.txt"
  # (bash 3.2 on a Mac: no associative arrays)
  local F_sodium F_opus F_uv F_udx F_dc gf
  for group in sodium opus uv udx dc; do
    printf -v "F_$group" '%s' "$(dc_cflags "$group" "$platform" "$arch" "$gen" | tr '\n' ' ')"
  done
  # A host build with gcc (build-host.sh sets DC_HOST_GCC=1; the phone builds
  # never do, so their flags and bytes are unchanged): gcc has no
  # -Wno-everything, so the upstream libraries get -w instead (their warnings
  # stay non-fatal and quiet), and our own code keeps -Werror except for
  # -Wsign-compare, which gcc 13 raises at dc_link.c's STUN_RESEND_MS compare
  # (correct with its positive constants; the cast waits for the next source
  # release, since src/ is pinned).
  if [ "${DC_HOST_GCC:-}" = 1 ]; then
    for group in sodium opus uv udx; do
      gf=F_$group
      printf -v "F_$group" '%s' "${!gf//-Wno-everything/-w}"
    done
    F_dc="$F_dc -Wno-error=sign-compare"
  fi
  {
    echo ".SUFFIXES:"
    echo "all:"
  } >>"$mk"
  local extra patched=""
  case $platform in ios | macos) dc_patch_udp "$here" "$out"; patched=$out/patched ;; esac
  while read -r group path; do
    extra=""
    case $group in
      sodium) src=$DC_SRC_LIBSODIUM/$path ;;
      opus) src=$DC_SRC_OPUS/$path ;;
      uv) src=$DC_SRC_LIBUV/$path
        # Apple: the patched udp.c, still finding libuv's own headers
        if [ -n "$patched" ] && [ "$path" = src/unix/udp.c ]; then
          src=$patched/$path
          extra="-iquote $DC_SRC_LIBUV/src/unix"
        fi ;;
      udx) src=$DC_SRC_LIBUDX/$path ;;
      dc) src=$here/$path ;;
    esac
    obj=$out/obj/$group/${path//\//_}
    obj=${obj%.c}.o
    gf=F_$group
    echo "$obj" >>"$out/objects.txt"
    {
      echo "all: $obj"
      echo "$obj: $src"
      printf '\t@mkdir -p %s && %s %s %s%s -c %s -o %s\n' "$(dirname "$obj")" "$cc" "$common" "${!gf}" "${extra:+ $extra}" "$src" "$obj"
    } >>"$mk"
  done < <(dc_list "$platform")
  jobs=$( (sysctl -n hw.ncpu 2>/dev/null || nproc 2>/dev/null || echo 4) | head -1)
  (cd "$here" && make -s -j"$jobs" -f "$mk" all) || dc_die "compiling for $platform $arch failed"
}

# The prefix maps that keep build paths out of the binaries.
dc_prefix_maps() {
  local here=$1 out=$2 spec name
  echo "-ffile-prefix-map=$here=/domovoi-calls -ffile-prefix-map=$out=/build"
  for spec in "${DC_PINS[@]}"; do
    name=$(echo "$spec" | cut -d'|' -f1)
    local var=DC_SRC_$(echo "$name" | tr '[:lower:]' '[:upper:]')
    echo "-ffile-prefix-map=${!var}=/third_party/$name"
  done
}
