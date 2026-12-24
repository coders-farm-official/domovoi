"""Every person-facing string about Friend Houses' extra protection.

The hybrid (X25519 + ML-KEM-768) connections of 1.6.0 (design note
PQ-HYBRID) are shown to people as **"Future-proof"** (owner decision
2026-12-03): a small badge on the card of each friend whose house has it,
and nothing at all on friends whose house doesn't yet (no "not safe" or
"standard" label: they just lack the badge). No label, button or list
entry says "quantum"; the explainer behind "What does this mean?" may, in
plain words, further down. Docs and SECURITY_PRIVACY.md use the technical
names (ML-KEM-768, post-quantum).

All of them live here and only here: the API hands them to the web page and
the phones, so changing a word is a one-line change.
"""

from __future__ import annotations

# The badge on an upgraded friend's card, and its one line.
PROTECTED_LABEL = "Future-proof"
PROTECTED_LINE = ("Messages between your houses recorded today are protected against being unlocked "
                  "later by far more powerful computers.")

# One tap away from the badge.
EXPLAINER_LINK = "What does this mean?"
EXPLAINER_TITLE = "Future-proof connections"
EXPLAINER = (
    "Someone could record your houses' encrypted connections today and try to unlock them years "
    "from now, with computers far more powerful than today's, such as quantum computers. "
    "Future-proof connections add a second lock that such computers aren't known to be able to open.",
    "It protects what your houses say to each other: messages and shared lists. It doesn't hide "
    "that your houses talk, which houses they are, when, or how much.",
    "It starts once both houses are updated. Anything sent before that stays as it was.",
    "Domovoi's connections travel through Tor, and Tor doesn't have this protection yet. Domovoi "
    "adds its own lock inside, so what your houses say stays protected even so.",
)

# A friend's house used to have it and now doesn't (it went back to an
# older Domovoi): connections stop until it updates, or an admin allows it.
CANT_CONNECT_LABEL = "Can't connect safely"
WENT_BACK_LINE = ("This friend's house used to have future-proof protection and now doesn't. That can "
                  "happen if they went back to an older Domovoi. Ask them to update.")
ALLOW_BUTTON = "Allow without future-proof protection"
ALLOW_CONFIRM = ("Connect to this friend without future-proof protection for up to 7 days? Only do this "
                 "if you know why their house changed. It turns back on by itself as soon as they update.")
# While an admin's allowance lasts (never the badge then).
OVERRIDE_LABEL = "Future-proof protection off"
OVERRIDE_LINE = "An admin allowed this on {start}. It ends on {end}, or sooner when their house updates."
END_OVERRIDE_BUTTON = "End this now"

# A friend's house shows a different security key than before: no override.
KEY_CHANGED_LINE = ("This friend's house has a different security key than before. To keep talking, "
                    "friend them again.")

# This house (shown on the Friend Houses page).
HOUSE_CANT = ("This house can't make future-proof connections right now. Restart Domovoi, or update it "
              "if this keeps happening.")
HOUSE_KEY_MISSING = ("This house's future-proof key is missing, probably because it was restored from an "
                     "older backup. Friends who already saw the old key will need to friend this house again.")
NEW_KEY_BUTTON = "Make a new key"
# R8-PQ-5: the key state couldn't be read (a database hiccup at start). No
# "Make a new key" for this: the key is very likely fine.
HOUSE_KEY_UNKNOWN = "Can't check this house's future-proof key right now. It's checked again in a few minutes."

# Away chat (the house's Away chat page, per phone).
PHONE_PROTECTED_LINE = "Chat from away is future-proof on this phone."
PHONE_NEEDS_UPDATE = "This phone needs an app update for future-proof protection."

# The phone's own away chat card (Settings). The apps carry these words
# themselves (a phone away may not reach the house to ask); they are kept
# here so the house, the docs and both apps say the same thing.
PHONE_CARD_PROTECTED = "Chat from away is future-proof."
PHONE_CARD_HOUSE_OLDER = ("Your house needs a Domovoi update for future-proof chat from away. "
                          "Chat still works and is still encrypted.")
PHONE_CARD_PIN_BROKEN = ("Your house used to have future-proof protection and now doesn't. "
                         "Connect on your home Wi-Fi to check it.")
#: The house is 1.6.0 or later (capabilities ``server_version``) but its
#: signed away document at the home check is v1: its own start-up check of
#: ML-KEM failed, so it signs v1 only. Replaces HOUSE_OLDER, and PIN_BROKEN
#: when that document is what broke the pin.
PHONE_CARD_HOUSE_CHECK_FAILED = ("Your house couldn't turn on future-proof chat \u2014 "
                                 "restarting it usually fixes this")


def explainer() -> dict[str, object]:
    return {"link": EXPLAINER_LINK, "title": EXPLAINER_TITLE, "paragraphs": list(EXPLAINER)}
