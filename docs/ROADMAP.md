# Roadmap

Where Domovoi is heading, honestly and without dates. We build in public
with a small team, so plans move when we learn something; this page moves
with them. What already works is in the README's
[Status and roadmap](../README.md#status-and-roadmap), and what changed
when is in the [release notes](RELEASE_NOTES.md).

Ideas and votes are welcome on [Discord](https://discord.gg/j3H5XamSxg)
and in [Discussions](https://github.com/coders-farm-official/domovoi/discussions),
or as a [feature request](https://github.com/coders-farm-official/domovoi/issues/new/choose).

## Now: 1.6.0

Being worked on: the next feature release, some of it not started or only
begun. Its changes will be listed as "(unreleased)" in the
[release notes](RELEASE_NOTES.md) as they reach `main`. What the latest release brought is in the README's
[Status and roadmap](../README.md#status-and-roadmap).

- **Fixes from testing the latest release** in real houses, rooms and
  phones.
- **"Someone new" in the phone apps:** the note that someone is waiting
  for an admin, and an admin phone's notice, with the next app release.
- **Listen along from Home's room cards,** not only from Music.
- **"Remember to …" offers a reminder,** instead of only remembering it.
- **Photos and files shared between friend houses,** over faster direct
  connections between friend houses, turned on from the Friend Houses
  page ([how it works](#fast-transfer-between-friend-houses-and-calls-from-away)).
- **Live calls from a room to your phone app,** house to app: a room
  rings the phones a person said are theirs, at home and from away. A
  call that can't connect says why.
- **Future-proof connections:** Friend Houses and chat from away add a
  post-quantum key exchange (ML-KEM-768, FIPS 203) on top of the existing
  X25519 Noise handshake, inside Tor. A "Future-proof" badge shows when
  both sides have it. Always on.
- **Plugins from any git host:** install from a public repo on GitHub,
  GitLab, Codeberg or your own server, through the same trust screen.
  Update checks happen only when an admin asks.
- **Close friends in Friend Houses:** an admin picks up to 8 close
  friends, on the web page and in both phone apps. Only close friends get
  the regular "online" checks and the "I'm back" note when the house
  starts. Every other friend is reached only when there's something to
  send, and shows "Last seen". Messages, shares, game moves and fast
  transfer still work with all of them.
- **A limit of 150 friend houses.** Each friend's access key goes into
  the description of the house's hidden (onion) address that Tor
  publishes, and Tor caps that description's size. Past the cap, the
  house would stop being reachable for all its friends at once; 150 stays
  well under it. Friend Houses is for friends and family, not
  social-media-sized friend lists.
- **Several hidden addresses for a house's friends,** 64 friends on each.
  It uses the address change that friends' houses have followed since
  1.5.0, so the protocol doesn't change and friends on older versions
  notice nothing. Admins can see which address each friend uses, in a
  section that is closed by default, for when something needs fixing.
  1.6.0 ships only after a real test between two houses over Tor passes.
- **Routines,** such as "Goodnight" and "Good morning": one phrase that
  does several things.
- **Back up the whole house and move it to a new machine.**
- **"Is my house OK?"** One place, and one question, for the house's
  health.
- **Phone backup to the house,** with Photos in the phone apps.
- **Cooking mode:** recipes step by step by voice, from common recipe
  formats.
- **A guest Wi-Fi card:** an admin sets the network's name and password,
  and the house prints a QR card or shows it on a screen. The password is
  never said out loud.
- **Compress and extract files** in Files, with an optional password.
- **Listening in on a kids' room,** like a baby monitor, and talking
  back. The chime and the listening light are an admin's choice for each
  kids' room.

### Fast transfer between friend houses, and calls from away

Tor is too slow for photos and files, so in 1.6.0 two friend houses can
connect straight to each other. It is off until an admin turns it on,
and then off for each friend until an admin turns it on for that friend.

- **Tor carries only the coordination:** small `DIRECT` messages on the
  friend session the houses already have, which is authenticated. Each
  house's internet address is swapped only after both admins agree, and
  only for an attempt one of the two houses started.
- **The houses then make a direct UDP path through their routers.** With
  UPnP or NAT-PMP, the router opens one UDP port only while a transfer
  runs. To learn its own address, a house asks two STUN servers run by
  open-source projects; that can be switched off. There is no relay, no
  DHT or public directory, and nothing run by us. Bulk data never falls
  back to Tor: when no direct path can be made, the page says why.
- **The link is encrypted end to end:** UDX with secret-stream (a Noise
  handshake, then XChaCha20-Poly1305), and each side accepts only the key
  the other sent over Tor for that attempt.
- **What arrives is checked:** data moves in 1 MiB chunks, each checked
  with SHA-256, with resume and daily limits an admin sets.
- **What it carries:** photos and files between friends. Games and other
  plugins don't use it: their moves go as plugin mail over the Tor friend
  session (`sdk.friend_houses`, SDK 1.19, up to 16 KB a message).

The same Tor-coordinated hole punching that links friend houses also links
your phone to your house when you're away, for calls in 1.6.0:

- The ringing and the call's setup go over the phone's away chat link,
  which already runs over Tor. The phone and the house swap their
  addresses, a fresh key pair and token halves there.
- The phone starts the punch with small authenticated (HMAC) probes, and the house
  answers wherever those probes came from, so it works without STUN too.
- The sound goes on a direct, encrypted UDP link between the phone and the
  house: UDX with secret-stream, the house's key checked against the one
  sent over Tor, and a post-quantum secret mixed in, shown as
  "Future-proof" on the phone. Audio is Opus. It never goes over Tor, and
  there is no relay.
- One small C library with libudx, libsodium and libopus is shared by the
  Android and iPhone apps.
- A call that can't connect says why, and the room is never disturbed.

More, on the 1.6.0 branch:
[how fast transfer keeps addresses and data safe](https://github.com/coders-farm-official/domovoi/blob/wf/160/docs/SECURITY_PRIVACY.md#faster-direct-connections-between-friend-houses-160),
[calls](https://github.com/coders-farm-official/domovoi/blob/wf/160/docs/SECURITY_PRIVACY.md#calls),
[the hybrid handshakes and the `DIRECT` and share messages](https://github.com/coders-farm-official/domovoi/blob/wf/160/docs/FRIEND_HOUSES_WIRE.md),
[calls from away for app builders](https://github.com/coders-farm-official/domovoi/blob/wf/160/docs/API_REFERENCE.md#calls-from-away-160-the-signalling-c2-and-c2b-the-audio-c3),
[the phones' calls library](https://github.com/coders-farm-official/domovoi/blob/wf/160/native/domovoi-calls/README.md),
[apps with friends for plugin makers](https://github.com/coders-farm-official/domovoi/blob/wf/160/docs/PLUGIN_DEVELOPMENT.md#422-apps-with-friends--sdkfriend_houses-sdk-119),
[the NAT test lab](https://github.com/coders-farm-official/domovoi/blob/wf/160/scripts/dev/fh_direct_natlab/README.md),
and the FAQ's
[Can I send files to a friend's house?](https://github.com/coders-farm-official/domovoi/blob/wf/160/docs/FAQ.md#can-i-send-files-to-a-friends-house)

## Next: 1.7.0

Planned for the release after 1.6.0. Both are still being designed, so
the details may change.

- **Online games with friends, with no game servers.** Turn-based games
  already work between friend houses in 1.6.0: each move goes as plugin
  mail over the Tor friend session
  ([what plugins can do today](https://github.com/coders-farm-official/domovoi/blob/wf/160/docs/PLUGIN_DEVELOPMENT.md#422-apps-with-friends--sdkfriend_houses-sdk-119),
  on the 1.6.0 branch). The plan is live, real-time play: the same
  Tor-coordinated hole punching that fast transfer uses would give a game
  a fast direct channel. One house hosts, and the friend's house connects
  straight to it over UDX with secret-stream, with the keys pinned over
  Tor. No matchmaking server, no relay, no account, and nothing run by
  us. Today the plugin SDK has mail only; a live channel is new SDK
  surface, and it gets a design and a security review before it is built.
  It builds on 1.6.0's close friends and several hidden addresses.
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
