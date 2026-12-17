# Roadmap

Where Domovoi is heading, honestly and without dates. We build in public
with a small team, so plans move when we learn something; this page moves
with them. What already works is in the README's
[Status and roadmap](../README.md#status-and-roadmap), and what changed
when is in the [release notes](RELEASE_NOTES.md).

Ideas and votes are welcome on [Discord](https://discord.gg/j3H5XamSxg)
and in [Discussions](https://github.com/coders-farm-official/domovoi/discussions),
or as a [feature request](https://github.com/coders-farm-official/domovoi/issues/new/choose).

## Now: 1.7.0

Being worked on: the next feature release. Both features are still being
designed, so the details may change. Its changes will be listed as
"(unreleased)" in the [release notes](RELEASE_NOTES.md) as they reach
`main`. What the latest release brought is in the README's
[Status and roadmap](../README.md#status-and-roadmap).

- **Fixes from testing the latest release** in real houses, rooms and
  phones.
- **Online games with friends, with no game servers.** Turn-based games
  already work between friend houses: each move goes as plugin mail over
  the Tor friend session
  ([what plugins can do today](PLUGIN_DEVELOPMENT.md#422-apps-with-friends--sdkfriend_houses-sdk-119)).
  The plan is live, real-time play: the same Tor-coordinated hole punching
  that fast transfer uses
  ([how it keeps addresses and data safe](SECURITY_PRIVACY.md#faster-direct-connections-between-friend-houses-160))
  would give a game a fast direct channel. One house hosts, and the
  friend's house connects straight to it over UDX with secret-stream, with
  the keys pinned over Tor. No matchmaking server, no relay, no account,
  and nothing run by us. Today the plugin SDK has mail only; a live channel
  is new SDK surface, and it gets a design and a security review before it
  is built. It builds on close friends and several hidden addresses.
- **Avatars you build.** Each person builds 3D avatars (VRM) from free
  CC0 kit parts, keeps up to 8, and wears one. The worn avatar can travel
  to friend houses for games, as its licence allows. Kids build freely at
  home; importing an avatar, or sending one to a friend house, needs an
  admin's OK once. The kits download with everything else at setup. It
  lives in the Games part of Domovoi.

## On their own tracks

Planned apart from the server's releases.

- **The iPhone app in the App Store.** The app works today when
  installed by hand; a store build is being prepared.
- **The Android app on F-Droid,** beside Google Play and the GitHub
  releases. The part that makes it possible is done and shipped: the app's
  release builds are reproducible, so F-Droid can check them and publish
  the signed file as it is ([how](../android/README.md#reproducible-builds)).
  The listing itself is not in F-Droid's catalog yet.
- **The Windows installer code-signed**, so one download
  turns the household gaming PC into a Domovoi server.

## Later

Wanted, not yet scheduled.

- **Guided resumes and letters.** The step-by-step flows that ask
  questions to build a resume or letter are built but held back; plain
  "write a cover letter" in Chat already works.
- **The USB stick tried on more real computers,** to take it out of
  preview (so far it has been tried in virtual machines) ([hardware validation](HARDWARE_VALIDATION.md)).
- **More Linux distributions,** such as Fedora and Arch, if people ask
  for them. Say so in [Discussions](https://github.com/coders-farm-official/domovoi/discussions).
- **TLS on the household network,** from the
  [hardening backlog](SECURITY_PRIVACY.md#hardening-backlog--deferred-in-v1-on-purpose)
  that v1 deferred on purpose.
