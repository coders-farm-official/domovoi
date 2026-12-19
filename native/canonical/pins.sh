# The canonical Android native libraries' pins (README.md beside this file).
# Sourced by build.sh; read by domovoi/tests/test_native_canonical.py, which
# holds them equal to the pins in native/domovoi-tor/build-android.sh,
# native/domovoi-calls/build-android.sh and
# android/native/sherpa-onnx/build-native.sh.

# NDK r29, the Linux zip, by its SHA-256 (the same file sherpa-onnx's
# rebuild pins; Google's repository lists its SHA-1 as
# 87e2bb7e9be5d6a1c6cdf5ec40dd4e0c6d07c30b).
NDK_REVISION=29.0.14206865
NDK_ZIP=android-ndk-r29-linux.zip
NDK_URL=https://dl.google.com/android/repository/$NDK_ZIP
NDK_SHA256=4abbbcdc842f3d4879206e9695d52709603e52dd68d3c1fff04b3b5e7a308ecf

# Rust, exactly: rustup checks every component against the release's own
# manifest; the build then checks the compiler's commit hash, so a toolchain
# that only calls itself 1.100.1 is refused.
RUST_VERSION=1.100.1
RUST_COMMIT=20ddd01716a87c0fcf06ae4752d85a4abc15bcdf
# The release manifest rustup installed from (its copy is
# lib/rustlib/multirust-channel-manifest.toml): the SHA-256 of what it says
# about every component (package, target, hash, xz_hash; one sorted line
# each; build.sh manifest_components), so this one pin pins the whole
# toolchain whichever rustup wrote the copy. "unpinned" until the first
# canonical run reports it; compare.py fails every build made while it is.
RUST_MANIFEST_SHA256=c61c219528e932f2b0cc90c883faab37669fa16faa4f6c369a74595473261ef0
RUST_TARGETS=(aarch64-linux-android armv7-linux-androideabi x86_64-linux-android i686-linux-android)

# cargo-ndk, from crates.io with its own lock file.
CARGO_NDK_VERSION=4.1.2

# Every ABI the app ships, both libraries.
ABIS=(arm64-v8a armeabi-v7a x86_64 x86)
LIBS=(tor calls)
