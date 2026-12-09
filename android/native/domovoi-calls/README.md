# libdomovoi_calls.so: calls from away's native library

Built from the repository's [`native/domovoi-calls`](../../../native/domovoi-calls/)
(the direct link and the call codec: libsodium, libopus 1.5.2, libuv, libudx,
all permissive) by its `build-android.sh`; its README says what it is, how to
rebuild it and how a release is made. The libraries are not in git: they will
be the `domovoi-calls-1.0.0` release of
[coders-farm-official/domovoi-models](https://github.com/coders-farm-official/domovoi-models),
**not published yet**. Here are only `SHA256SUMS`, the hash of each ABI's
library, and `BUILD-INFO.txt`, what built them.

The app's Gradle task `domovoiCallsLibs` packages each ABI it ships: until
the release is published only with `-Pdomovoi.calls.fromSource` (a local
build-android.sh's, as F-Droid will) or `-Pdomovoi.calls.url`, otherwise
none (`NativeCalls.available` is then false). Whatever it packages must
match `SHA256SUMS`, or the build stops. `NativeCallsLibraryTest` checks
what it packaged.
