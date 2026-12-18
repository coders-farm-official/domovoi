# App name and subtitle options

Owner decision (core-0342): drop "AI" from the iPhone app's name. Domovoi stays
the product name. No promise of AI, no car mode. Both fields are 30 characters
at most (App Store Connect counts characters; checked by
`domovoi/tests/test_ios_store.py`).

| # | Name | chars | Subtitle | chars |
|---|---|---|---|---|
| 1 (default) | Domovoi: Home Computer | 22 | Your music and files, at home | 29 |
| 2 | Domovoi: your home, at home | 27 | Music, photos, calls, files | 27 |
| 3 | Domovoi: Home Media & Files | 27 | Rooms, photos and calls at home | 31 |

**Default until the owner picks: option 1.** `name.txt` and `subtitle.txt` hold
it. It says what the product is ("home computer system", the same words the
description opens with), keeps the subtitle already in use, and promises
nothing the phone doesn't do. Option 2 is warmer but says less about what the
app does. Option 3 is the most literal and drops "computer", which is the
project's own word for the server.

To switch: put the chosen name in `name.txt` and subtitle in `subtitle.txt`.
The assistant is described in the description as a server feature reached
through the house; the phone itself has no chat.
