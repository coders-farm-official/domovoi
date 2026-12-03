# Roadmap

Where Domovoi is heading, honestly and without dates. We build in public
with a small team, so plans move when we learn something; this page moves
with them. What already works is in the README's
[Status and roadmap](../README.md#status-and-roadmap), and what changed
when is in the [release notes](RELEASE_NOTES.md).

Ideas and votes are welcome on [Discord](https://discord.gg/j3H5XamSxg)
and in [Discussions](https://github.com/coders-farm-official/domovoi/discussions),
or as a [feature request](https://github.com/coders-farm-official/domovoi/issues/new/choose).

## Now: 1.5.1

Being worked on: fixes and small follow-ups to the latest release. Their
changes will be listed as "(unreleased)" in the
[release notes](RELEASE_NOTES.md) as they reach `main`. What the latest release brought is in the README's
[Status and roadmap](../README.md#status-and-roadmap).

- **Fixes from testing the latest release** in real houses, rooms and
  phones.
- **Asks that wait for an admin reach the admins:** "Someone new" waits
  until an admin answers, and anyone not signed in as admin sees that
  someone is waiting.

## 1.6.0

Planned for the next feature release, not started or only begun.

- **Listen along from Home's room cards,** not only from Music.
- **"Remember to …" offers a reminder,** instead of only remembering it.
- **Photos and files shared between friend houses,** over faster direct
  connections between friend houses, turned on from the Friend Houses
  page.
- **Live calls from a room to your phone app,** house to app, with
  voice messages when a live call can't connect.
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
- **Car mode** in the phone app: maps, directions, voice and music that
  work offline first.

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
