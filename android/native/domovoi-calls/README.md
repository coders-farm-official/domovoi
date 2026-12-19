# libdomovoi_calls.so: calls from away's native library

Built from the repository's [`native/domovoi-calls`](../../../native/domovoi-calls/)
(the direct link and the call codec: libsodium, libopus 1.5.2, libuv, libudx,
all permissive) by its `build-android.sh`; its README says what it is, how to
rebuild it and how a release is made. The libraries are not in git: they are
the published `domovoi-calls-1.0.2-linux1` release of
[coders-farm-official/domovoi-models](https://github.com/coders-farm-official/domovoi-models/releases/tag/domovoi-calls-1.0.2-linux1),
the canonical Linux build of the 1.0.2 sources (two unlike builders, the
same bytes: [`native/canonical/README.md`](../../../native/canonical/README.md)).
Here are only `SHA256SUMS`, the hash of each ABI's library, and
`BUILD-INFO.txt`, what built them.

The app's Gradle task `domovoiCallsLibs` packages each ABI it ships:
downloaded from that release (cached in the Gradle home), or with
`-Pdomovoi.calls.fromSource` (a local build-android.sh's, as F-Droid will)
or `-Pdomovoi.calls.url`. Whatever it packages must match `SHA256SUMS`, or
the build stops. `NativeCallsLibraryTest` checks
what it packaged.
