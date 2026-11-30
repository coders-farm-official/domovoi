# Roadmap

Where Domovoi is heading, honestly and without dates. We build in public
with a small team, so plans move when we learn something; this page moves
with them. What already works is in the README's
[Status and roadmap](../README.md#status-and-roadmap), and what changed
when is in the [release notes](RELEASE_NOTES.md).

Ideas and votes are welcome on [Discord](https://discord.gg/j3H5XamSxg)
and in [Discussions](https://github.com/coders-farm-official/domovoi/discussions),
or as a [feature request](https://github.com/coders-farm-official/domovoi/issues/new/choose).

## Now

Being worked on: the next release, 1.5.0. Its changes will be listed
under "1.5.0 (unreleased)" in the [release notes](RELEASE_NOTES.md) as
they reach `main`.

Built for 1.5.0 so far:

- **Chat with the house from away,** from the phone app, with a signed
  setup.
- **Listen along:** a phone plays what a room is playing.
- **Satellites inside their room,** several to a room; see
  [rooms and their satellites](SPARE_DEVICE_SATELLITES.md#rooms-and-their-satellites).
- **Games and cards built in,** on the dashboard's Play page.
- **Photos and videos,** set up the first time you open them.
- **The offline kit:** a server with internet copies what an install
  needs to a USB drive, for a Linux, Windows or Mac install that never
  goes online, and for adding rooms and updating later.
- **Typed house commands** in chat, and questions you can hear are
  questions.
- **Who's using this phone or browser,** and a person's own devices
  approving a second one.
- **The round 7 security fixes.**

## Next

Planned, not started or only begun.

- **The iPhone app in the App Store.** The app works today when
  installed by hand; a store build is being prepared, on its own track
  apart from the server's releases.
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
- **Routines,** such as "Goodnight" and "Good morning": one phrase that
  does several things.
- **Back up the whole house and move it to a new machine.**
- **"Is my house OK?"** One place, and one question, for the house's
  health.
- **Phone backup to the house,** with Photos in the phone apps.
- **Cooking mode:** recipes step by step by voice, from common recipe
  formats.
- **Photos and documents shared between friend houses.**
- **More Linux distributions,** such as Fedora and Arch, if people ask
  for them. Say so in [Discussions](https://github.com/coders-farm-official/domovoi/discussions).
- **TLS on the household network,** from the
  [hardening backlog](SECURITY_PRIVACY.md#hardening-backlog--deferred-in-v1-on-purpose)
  that v1 deferred on purpose.
