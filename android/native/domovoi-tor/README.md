# libdomovoi_tor.so: away chat's Tor

Built from the repository's [`native/domovoi-tor`](../../../native/domovoi-tor/)
crate (Arti, MIT OR Apache-2.0) by its `build-android.sh`; the crate's
README says what it is, how to rebuild it, and how a new Arti is released.
The libraries themselves are not in git: they are the
`domovoi-tor-arti-0.49.0-pq1-linux1` release of
[coders-farm-official/domovoi-models](https://github.com/coders-farm-official/domovoi-models/releases/tag/domovoi-tor-arti-0.49.0-pq1-linux1),
the canonical Linux build of the `-pq1` sources (two unlike builders, the
same bytes: [`native/canonical/README.md`](../../../native/canonical/README.md)).
Here are only `SHA256SUMS`, the hash of each ABI's library, and
`BUILD-INFO.txt`, what built them.

The app's Gradle task `domovoiTorLibs` downloads each ABI it packages (or,
with `-Pdomovoi.tor.fromSource`, takes a local build-android.sh's, as
F-Droid does), holds it to `SHA256SUMS`, and stops the build on any
mismatch. `NativeTorLibraryTest` checks what it verified.
