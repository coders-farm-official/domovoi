"""A help entry for every error code the dashboard can show.

An error the dashboard shows carries a code: a refusal header
(``X-Domovoi-Refusal: ai-off`` / ``internet-off``), a chat reply's
``stats.error_code``, a picture upload's or a chat voice turn's ``code``,
the plugin installer's ``{error: {code}}``, a music name's ``{code}``. "Ask
Domovoi about this" on an error toast opens help prefilled with that code;
these entries are what help then finds, indexed with the manual
(:func:`domovoi.help_desk.index.error_passages`), each pointing at the
manual page (``piece``) that explains the area.

``domovoi/tests/test_help_desk_coverage.py`` scans the code for every code
those places can send and fails when one has no entry here: a new error
without help text fails the tests.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ErrorHelp:
    title: str
    text: str
    #: The manual piece (``#manual/<piece>``) for the area.
    piece: str


def _e(title: str, text: str, piece: str) -> ErrorHelp:
    return ErrorHelp(title, text, piece)


_PLUGIN_ZIP = (
    " The file isn't a plugin Domovoi can install as it is. Download it again from the "
    "plugin's own page, or ask its author for a fixed release."
)
_PLUGIN_AUTHOR = (
    " This is a problem in the plugin itself, not in your Domovoi: tell the plugin's author, "
    "with the message the dashboard showed."
)
_PLUGIN_RETRY = " Try the install again from Plugins; if it keeps failing, use Report a problem."

ERROR_CODES: dict[str, ErrorHelp] = {
    # ── refusals every page can meet ─────────────────────────────────────
    "ai-off": _e(
        "AI features are turned off",
        "The household turned AI chat and questions off (Settings → Chat & AI → Models → AI chat and "
        "questions). Chat and picture reading stay off until an admin turns it on; voice "
        "commands, the manual and its search keep working.",
        "models",
    ),
    "internet-off": _e(
        "The internet is turned off for Domovoi",
        "This Domovoi is set to never use the internet (Settings → Privacy → Internet), so anything "
        "that would go online is refused. An admin can change the answer to Yes or Sometimes.",
        "internet",
    ),
    # ── Files → Extract here (1.6.0) ────────────────────────────────────
    "password_needed": _e(
        "That zip is locked with a password",
        "It was made with a password, so Domovoi asks for it before unpacking. Type the password "
        "whoever made the zip gave you; Domovoi doesn't know it.",
        "files",
    ),
    "wrong_password": _e(
        "That password doesn't open the zip",
        "Check the password with whoever made the zip (capitals count) and type it again. "
        "Nothing was unpacked.",
        "files",
    ),
    # ── the admin password typed again ──────────────────────────────────
    "admin_password_mismatch": _e(
        "That isn't the admin password",
        "Support sessions and the house identity backup ask for the admin password again, even "
        "when you're signed in. Type it again (capitals count). Each wrong try counts toward the "
        "wait after too many wrong passwords.",
        "rooms",
    ),
    # ── "this is me": a device acting as its person ─────────────────────
    "claim_key_required": _e(
        "This phone or browser can't prove whose it is",
        "Changing a person's own settings (their music mix) from a phone or browser needs the "
        "key it was handed when it said \"this is me\" on that person's People page. This one "
        "has no key, or an out-of-date one: say \"this is me\" again on the person's People page "
        "(Settings → Household → People), or ask an admin to make the change.",
        "people",
    ),
    "device_key_missing": _e(
        "This phone or browser didn't send its key",
        "Every phone and browser gets a key from the house that proves which device it is. This "
        "one asked about itself without it, so the house can't change whose it is. On a phone, "
        "update the Domovoi app and try again. A browser loses its key when its site data is "
        "cleared. Either way, an admin can confirm it (Settings → Household → People), or sign in "
        "as admin on this phone.",
        "people",
    ),
    # ── "this is me" on a second device: claim approval (1.5.0) ─────────
    "claimed_elsewhere": _e(
        "Someone's other phone or browser already says it's them",
        "That person is linked to another phone or browser already. Press \"Ask their devices\" "
        "and say yes on one of their phones or browsers, or an admin can add this one on the "
        "dashboard (Settings → Household → People), or sign in as admin on this phone.",
        "people",
    ),
    "claim_needs_admin": _e(
        "Only an admin can add this phone or browser",
        "This one can't ask the person's devices: it can't prove which device it is yet (an app "
        "from before 1.5.0), or none of the person's phones or browsers can say yes. Giving a "
        "phone or browser a new key in place of one it lost is always an admin's yes. On the "
        "browser itself, an admin can sign in and then pick the name, or press add me, again. A "
        "phone app that lost its key asks an admin to confirm it.",
        "people",
    ),
    "claim_needs_approval": _e(
        "This phone or browser needs a yes first",
        "It said \"this is me\" before claims had keys, so it can't prove it's that device. Ask "
        "the person's other phones or browsers, or an admin, to confirm it, then say \"this is "
        "me\" again.",
        "people",
    ),
    "claim_blocked": _e(
        "The person's device said no",
        "One of their phones or browsers answered no, so this one can't ask again for an hour. An "
        "admin can clear the wait under Settings → Phones & browsers, or sign in on the dashboard in "
        "that browser and pick the name there.",
        "people",
    ),
    "claim_request_closed": _e(
        "That request isn't waiting any more",
        "It was already answered (on another device, or by an admin), cancelled, or it ran out "
        "after 5 minutes. Nothing more to do here; ask again if it's still needed.",
        "people",
    ),
    "claim_request_pending": _e(
        "Another ask for this phone or browser is waiting",
        "Something else asked to confirm this phone or browser a moment ago. If it wasn't you, "
        "don't say yes to it. Try again in 5 minutes, or ask an admin.",
        "people",
    ),
    "claim_not_needed": _e(
        "No need to ask",
        "This phone or browser is that person's already, or nobody else has them yet (then "
        "\"this is me\" works on its own), or it already has its key.",
        "people",
    ),
    "claim_not_approver": _e(
        "Only that person's own devices can answer",
        "Requests to be someone's phone or browser are shown to, and answered by, that person's "
        "own phones and browsers and the house's admins.",
        "people",
    ),
    "claim_code_needed": _e(
        "That press couldn't be used",
        "You pressed \"yes, this is me\", but the house couldn't tell this is the browser that "
        "asked, and no code was counted against you. If the browser no longer holds the key it "
        "asked with (its cookies were cleared, say), wait 5 minutes and press ask again. Otherwise "
        "type the 4-digit code under Settings → Household → Phones & browsers.",
        "people",
    ),
    "claim_code_mismatch": _e(
        "That isn't the code the phone shows",
        "A yes that gives a phone or browser its key (a first one, or a new one that signs out "
        "whatever uses its old one) needs the 4-digit code shown on the asking device, typed. Look "
        "at that phone or browser and type its code; if nothing near you is asking, say no.",
        "people",
    ),
    "person_exists": _e(
        "Someone here already has that name",
        "\"Someone new\" was given a name a person in the household already has. If that's you, "
        "pick your name instead; if it's someone else with the same name, add a surname or a "
        "nickname so voice ID can tell you apart.",
        "people",
    ),
    "too_many_waiting": _e(
        "Too many people waiting",
        "Too many people are already waiting for an admin to add them. Ask an admin to answer "
        "the waiting asks in Settings, Phones & browsers, then try again.",
        "people",
    ),
    "too_many_from_here": _e(
        "Too many new people asked from here",
        "Five asks to add someone new came from this network address in the last hour, which is "
        "the most Domovoi takes from one place. Wait an hour and try again, or ask an admin to "
        "add you.",
        "people",
    ),
    "too_many_requests": _e(
        "Too many asks",
        "This phone or browser asked three times in 10 minutes. Wait 10 minutes and try again, or "
        "ask an admin.",
        "people",
    ),
    "shared_screen": _e(
        "This is a shared screen",
        "A shared screen is the whole household's, so it can't be anyone's and its chats are "
        "shared. An admin can unmark it in Settings → Phones & browsers.",
        "people",
    ),
    # ── chat replies (stats.error_code) ──────────────────────────────────
    "chat_failed": _e(
        "Something went wrong with that message",
        "Domovoi hit a problem answering it, so nothing was done. Your message is back in the "
        "box: send it again. If it keeps happening, an admin can see what went wrong in "
        "Settings → System → Health → Recent problems.",
        "chat",
    ),
    "thread_not_found": _e(
        "That chat isn't there any more",
        "The chat was deleted, or it's a private chat of someone else's that this phone or "
        "browser can't see. Start a new chat, or open the chat from the list again.",
        "chat",
    ),
    "model_missing": _e(
        "The chat model isn't installed",
        "The model that answers chat isn't on this server yet. An admin installs it from "
        "Settings → Chat & AI → Models.",
        "models",
    ),
    "model_unreachable": _e(
        "The model service isn't answering",
        "Domovoi couldn't reach Ollama, the service that runs its models. Restarting the server "
        "usually brings it back (Settings → System → About & updates → Restart Domovoi).",
        "troubleshooting",
    ),
    "model_timeout": _e(
        "The model took too long",
        "The answer didn't start in time; a model that was asleep can take a minute to load on "
        "a server without a graphics card. Send the message again.",
        "models",
    ),
    "model_memory": _e(
        "Not enough memory for the model",
        "The server ran out of memory loading the model. Close other heavy programs on it, or an "
        "admin can pick a smaller model in Settings → Chat & AI → Models.",
        "models",
    ),
    "model_error": _e(
        "The model failed",
        "The model service returned an error for this message. Send it again; if it keeps "
        "happening, check Settings → Chat & AI → Models and use Report a problem.",
        "models",
    ),
    "model_not_added": _e(
        "That model isn't one of this house's",
        "It runs on the internet, or Domovoi can't tell that it doesn't, so only an admin can have the "
        "house use it: Settings → Chat & AI → Models.",
        "models",
    ),
    "model_internet_off": _e(
        "Internet access is off",
        "The model picked runs on the internet, or Domovoi can't tell that it doesn't, and your "
        "internet answer is No. Pick a model that runs at home (Settings → Chat & AI → Models).",
        "models",
    ),
    "model_waiting": _e(
        "The AI is waiting for an admin",
        "The model picked runs on the internet and nobody has agreed to it, so nothing is sent to it. An "
        "admin can agree, or pick a model that runs at home: Settings → Chat & AI → Models.",
        "models",
    ),
    "empty_reply": _e(
        "The model gave an empty answer",
        "The model finished without saying anything. Send the message again, or ask it in other "
        "words.",
        "chat",
    ),
    "vision_model_missing": _e(
        "Pictures need the vision model",
        "Reading pictures and screenshots needs the vision model, which isn't installed (or none "
        "is set). An admin adds it in Settings → Chat & AI → Models.",
        "models",
    ),
    "vision_unsupported": _e(
        "This model can't read pictures",
        "The model chosen for pictures can't take images. An admin picks a vision model in "
        "Settings → Chat & AI → Models.",
        "models",
    ),
    # ── chat picture uploads ─────────────────────────────────────────────
    "unsupported_format": _e(
        "That picture format isn't supported",
        "Chat reads JPEG, PNG, GIF, WebP and BMP pictures. A phone's HEIC photo can be shared as "
        "JPEG instead (most phones offer \"most compatible\").",
        "chat",
    ),
    "too_many_pixels": _e(
        "That picture is too large",
        "The picture has more pixels than chat takes. Send a smaller copy or a screenshot of the "
        "part that matters.",
        "chat",
    ),
    "file_too_large": _e(
        "That file is too large",
        "Chat takes pictures up to 20 MB. Send a smaller copy.",
        "chat",
    ),
    # ── chat documents and try again ─────────────────────────────────────
    "unreadable": _e(
        "That document couldn't be read",
        "Domovoi couldn't read the file you attached: it may be damaged, password-protected, "
        "scanned pages with no text, or a format chat doesn't take (old .doc and .rtf files: "
        "save them as .docx or PDF first). The message says which.",
        "ask-document",
    ),
    "missing": _e(
        "The attached document is gone",
        "The document a chat was asked about is no longer on this Domovoi (it was removed or the "
        "attachment expired). Attach it again to ask more about it.",
        "ask-document",
    ),
    "not_found": _e(
        "Domovoi couldn't find that in the document",
        "The passages Domovoi found don't answer the question, so it says so instead of guessing. "
        "Ask with words the document uses, or attach the right file.",
        "ask-document",
    ),
    "already_retried": _e(
        "That reply is already being tried again",
        "Another try again on the same reply is running, or has already replaced it. Wait for it "
        "to finish; the chat shows the new reply.",
        "chat",
    ),
    # ── the heads-up before shaky results (documents plan D3) ────────────
    "already_answered": _e(
        "That heads-up was answered already",
        "An option was already picked on that card, here or on another device; the answer is under it.",
        "good-and-not",
    ),
    "stale": _e(
        "A newer message followed that heads-up",
        "A card answers only while it is the chat's last message. Ask the question again.",
        "good-and-not",
    ),
    "bad_option": _e(
        "That isn't one of the card's options",
        "Pick one of the buttons on the card. Reload the chat if they look out of date.",
        "good-and-not",
    ),
    "busy": _e(
        "The home server is busy reading",
        "It reads one letter per phone at a time, and two letters or two long documents in the house. Wait for "
        "the one under way to finish, then try again.",
        "good-and-not",
    ),
    "letter_blurry": _e(
        "Read from a blurry photo",
        "You sent a letter photo past its blurry heads-up, so some words may be guessed. Check the dates and "
        "amounts on the letter, or take the photo again in good light.",
        "letters",
    ),
    "letter_handwriting": _e(
        "Read from handwriting",
        "Handwriting is hard for Domovoi's picture model. Check every name, date and number against the letter.",
        "letters",
    ),
    "not_a_card": _e(
        "That message is no heads-up card",
        "Only a heads-up card has options to pick. Reload the chat.",
        "good-and-not",
    ),
    "stale_version": _e(
        "A newer version of the draft came in",
        "While you were editing the draft by hand, someone else (or another device, or a change "
        "asked for in the chat) saved a newer version, so your edit wasn't saved over it. Your text "
        "is still in the editor: copy it if you need it, open the newest version from the version "
        "picker, and make your change there.",
        "drafts",
    ),
    # ── videos in chat (domovoi/chat_video, web/backend/api/chat_videos.py)
    "video_too_long": _e(
        "That video is too long",
        "Videos up to 3 minutes can be attached. Trim it on the phone first, or send the part you want to "
        "ask about.",
        "ask-video",
    ),
    "video_too_large": _e(
        "That video file is too large",
        "Videos up to 2 GB can be attached. Send a shorter clip, or record it at a lower quality.",
        "ask-video",
    ),
    "video_unsupported": _e(
        "That video format isn't supported",
        "Chat takes MP4, MOV and WebM videos (H.264 or HEVC, the way phones record them). Share the video "
        "from your phone as MP4 and try again.",
        "ask-video",
    ),
    "video_unreadable": _e(
        "That video couldn't be read",
        "Domovoi couldn't read the video: it may be damaged, or it was still being saved on the phone when "
        "it was sent. Open it on the phone to check it plays, then attach it again.",
        "ask-video",
    ),
    "video_no_room": _e(
        "The home server is short of disk space",
        "There isn't room on the server for the video while it is watched. Free some space (Settings → "
        "System → Health shows the disks), then attach it again.",
        "ask-video",
    ),
    "video_no_tools": _e(
        "This server can't read videos",
        "Watching a video needs ffmpeg on the home server, and it isn't installed there. Whoever looks "
        "after the server installs it (on Linux, the package is called ffmpeg).",
        "ask-video",
    ),
    "video_missing": _e(
        "The video was gone",
        "The video wasn't on the server any more when Domovoi went to watch it (it may have been removed "
        "during a restart). Attach it again to try once more.",
        "ask-video",
    ),
    "video_interrupted": _e(
        "Watching the video kept being interrupted",
        "The server stopped several times while watching this video, so Domovoi stopped trying. Attach it "
        "again; if it keeps happening, use Report a problem.",
        "ask-video",
    ),
    "video_failed": _e(
        "Domovoi couldn't finish watching the video",
        "Something went wrong while watching it. Attach it again to try once more; if it keeps happening, "
        "use Report a problem.",
        "ask-video",
    ),
    # ── the app's chat mic ───────────────────────────────────────────────
    "core_timeout": _e(
        "Domovoi took too long to answer",
        "The voice turn didn't finish in time; a model loading for the first time can be slow. "
        "Try again.",
        "phone-chat",
    ),
    # ── lookups (Chat → look things up, W1) ──────────────────────────────
    "lookup_timeout": _e(
        "The lookup took too long",
        "Looking it up didn't finish in time: the search helper, Wikipedia or the page was slow. "
        "Try again, or ask in other words.",
        "lookups",
    ),
    "too_many": _e(
        "Too many lookups this minute",
        "Domovoi limits how many lookups it makes a minute, per device and for the whole house. "
        "Wait a minute and try again.",
        "lookups",
    ),
    "core_unreachable": _e(
        "Domovoi's voice service isn't answering",
        "The Domovoi server's voice service (the core) isn't answering; it may be restarting. "
        "Wait a minute and try again, or restart the server.",
        "restart",
    ),
    # ── music names ("when I say X I mean Y") ────────────────────────────
    "alias_taken": _e(
        "That name already means something else",
        "The name is already set for another artist, album or song. Replace it, or pick another "
        "name.",
        "music",
    ),
    "empty": _e("The name is empty", "Type or say the name you want to use.", "music"),
    "too_long": _e("The name is too long", "Pick a shorter name.", "music"),
    "nothing_to_say": _e(
        "The name has nothing to say",
        "A name needs letters or numbers that can be spoken.",
        "music",
    ),
    "retry": _e(
        "Someone else changed that name at the same moment",
        "Two changes to the same name met. Try it again.",
        "music",
    ),
    "already_its_name": _e(
        "That's already its name",
        "The library already finds it by that name, so there is nothing to add.",
        "music",
    ),
    # ── the plugin installer ({error: {code}}) ───────────────────────────
    "bad_request": _e("The install request was incomplete",
                      "The dashboard sent an install request the server couldn't use." + _PLUGIN_RETRY, "plugins"),
    "bundled_plugin": _e("That plugin comes with Domovoi",
                         "A bundled plugin (like Radio) updates with Domovoi itself, not from Plugins.", "plugins"),
    "confirm_in_progress": _e("An install is already running",
                              "Another install or upgrade of this plugin is still going. Wait for it to finish.",
                              "plugins"),
    "github_unreachable": _e("Couldn't reach GitHub",
                             "Domovoi couldn't reach GitHub to get the plugin: there was no connection, no "
                             "answer in time, or a certificate problem. Check that the house is online, "
                             "then try again.", "plugins"),
    "dev_mode": _e("The plugin is in development mode",
                   "This plugin was registered from a folder for development, so it can't be changed "
                   "from Plugins.", "plugins"),
    "dev_registration": _e("The plugin is a development registration",
                           "A plugin registered from a folder is managed from that folder, not installed "
                           "over.", "plugins"),
    "downgrade_across_migrations": _e(
        "That version is older and changed its data",
        "Going back to that version would leave the plugin's data newer than its code, so Domovoi "
        "won't do it.", "plugins"),
    "downgrade_requires_force": _e("That version is older",
                                   "Installing an older version needs the admin to confirm it.", "plugins"),
    "checksum_mismatch": _e("The update didn't match its checksum",
                            "The downloaded plugin file isn't the one its release lists, so nothing was "
                            "installed. Try the update again later; if it keeps happening, tell the "
                            "plugin's author.", "plugins"),
    "checksum_missing": _e("The release has no checksum for this file",
                           "The plugin's release lists no checksum for its zip, so Domovoi didn't install "
                           "it." + _PLUGIN_AUTHOR, "plugins"),
    "endpoint_tier_conflict": _e("The plugin's routes disagree",
                                 "The plugin declares a route on two access levels." + _PLUGIN_AUTHOR, "plugins"),
    "github_download_failed": _e("The download from GitHub failed",
                                 "Domovoi couldn't download the plugin's release. Check the internet setting "
                                 "and try again.", "plugins"),
    "github_repo_unavailable": _e("That GitHub page isn't available",
                                  "The repository wasn't found, is private, or has no release to install.",
                                  "plugins"),
    "github_url_invalid": _e("That isn't a GitHub plugin address",
                             "Paste the plugin's GitHub page address (github.com/owner/name).", "plugins"),
    "bundled_incompatible": _e("The built-in copy can't take over this plugin's data",
                               "The plugin you uninstalled left data from a newer version than the one built "
                               "into Domovoi. Install that version, or a newer one, from its zip file instead.",
                               "plugins"),
    "bundled_invalid": _e("The built-in copy of this plugin is damaged",
                          "Domovoi's own copy of the plugin failed its checks. Updating Domovoi puts it right.",
                          "plugins"),
    "install_dir_exists": _e("The plugin's folder is already there",
                             "A folder from an earlier install is in the way." + _PLUGIN_RETRY, "plugins"),
    "install_failed": _e("The install failed",
                         "Something went wrong while installing; nothing was left half-installed." + _PLUGIN_RETRY,
                         "plugins"),
    "internet_off": _e("Installing from the internet is turned off",
                       "This Domovoi is set to never use the internet (Settings → Privacy → Internet). Install "
                       "the plugin from a zip file instead.", "plugins"),
    "layout_invalid": _e("The plugin's files aren't laid out right", "The plugin's folders are wrong." + _PLUGIN_ZIP,
                         "plugins"),
    "lockfile_unreadable": _e("The plugin's requirements list can't be read",
                              "Its requirements.lock is broken." + _PLUGIN_AUTHOR, "plugins"),
    "manifest_invalid": _e("The plugin's manifest is invalid",
                           "Its domovoi-plugin.toml breaks the rules, or targets another Domovoi version."
                           + _PLUGIN_AUTHOR, "plugins"),
    "manifest_missing": _e("The plugin has no manifest",
                           "There's no domovoi-plugin.toml in it." + _PLUGIN_ZIP, "plugins"),
    "migration_drift": _e("The plugin's data changes don't match",
                          "Its database migrations changed after they were installed." + _PLUGIN_AUTHOR, "plugins"),
    "migration_failed": _e("The plugin's data setup failed",
                           "Its database migration failed; the install was undone." + _PLUGIN_AUTHOR, "plugins"),
    "migration_lint": _e("The plugin's data setup isn't allowed",
                         "Its migrations break Domovoi's rules." + _PLUGIN_AUTHOR, "plugins"),
    "not_installed": _e("That plugin isn't installed",
                        "There's nothing by that name to change; reload Plugins.", "plugins"),
    "open_endpoint_scan_busy": _e("The house was too busy to check the plugin",
                                  "Checking which of its routes need no sign-in took too long while the "
                                  "house was busy (starting up, or under heavy load). Nothing was installed. "
                                  "Try the install again in a minute.", "plugins"),
    "open_endpoint_scan_failed": _e("The plugin's open routes couldn't be checked",
                                    "Domovoi couldn't check which of its routes need no sign-in." + _PLUGIN_AUTHOR,
                                    "plugins"),
    "orphan_schema": _e("Old plugin data is in the way",
                        "Data from an earlier copy of this plugin is still in the database. An admin removes "
                        "it before installing again.", "plugins"),
    "pip_install_failed": _e("The plugin's requirements didn't install",
                             "Its Python packages failed to install (no internet, or a package that won't "
                             "build here)." + _PLUGIN_RETRY, "plugins"),
    "plugin_file_too_large": _e("A file in the plugin is too large", "One of its files is over the limit." + _PLUGIN_ZIP,
                                "plugins"),
    "restart_required": _e("Restart Domovoi first",
                           "This plugin was updated and its new version waits for a restart, so its cleanup "
                           "can't run yet. Restart Domovoi (Settings → System), then uninstall it again. Or "
                           "remove it without running its cleanup.", "plugins"),
    "source_change": _e("This plugin came from GitHub",
                        "A plugin installed from GitHub can only be updated from GitHub, so a link to "
                        "another place can't replace it. To move it, uninstall it (you can keep its data) "
                        "and install it again from the new link.", "plugins"),
    "repo_changed": _e("The plugin's repository moved or changed owner",
                       "Its GitHub repository isn't the one it was installed from, so no update is installed "
                       "from it. Reinstall the plugin from its new address if you trust it.", "plugins"),
    "requirements_conflict":_e("The plugin needs other versions of Domovoi's packages",
                                "Its requirements clash with what Domovoi uses." + _PLUGIN_AUTHOR, "plugins"),
    "requirements_sdist": _e("The plugin needs a package that would be built here",
                             "Domovoi installs only prebuilt packages." + _PLUGIN_AUTHOR, "plugins"),
    "requirements_unresolvable": _e("The plugin's requirements can't be met",
                                    "No set of packages satisfies them." + _PLUGIN_AUTHOR, "plugins"),
    "slug_exists": _e("A plugin with that name is installed",
                      "Upgrade it instead, or uninstall it first.", "plugins"),
    "staged_id_unknown": _e("The install expired",
                            "The checked plugin waiting for your confirmation is gone (a restart, or too long). "
                            "Start the install again.", "plugins"),
    "staging_modified": _e("The plugin changed while waiting",
                           "Its files changed between the check and the confirm. Start the install again.",
                           "plugins"),
    "upgrade_failed": _e("The upgrade failed",
                         "The upgrade was undone and the old version kept." + _PLUGIN_RETRY, "plugins"),
    "upgrade_missing": _e("There's nothing to upgrade",
                          "That plugin isn't installed, so it can't be upgraded.", "plugins"),
    "upgrade_same_version": _e("That version is already installed",
                               "The file is the version you already have.", "plugins"),
    "upgrade_slug_mismatch": _e("That's a different plugin",
                                "The file you picked is another plugin, not an upgrade of this one.", "plugins"),
    "web_import_hygiene": _e("The plugin's dashboard code imports what it may not",
                             "Its web part reaches into Domovoi's core." + _PLUGIN_AUTHOR, "plugins"),
    "zip_bad_layout": _e("The zip isn't laid out like a plugin", "The folders inside are wrong." + _PLUGIN_ZIP,
                         "plugins"),
    "zip_bad_path": _e("The zip has an unsafe path", "A file inside points outside the plugin." + _PLUGIN_ZIP,
                       "plugins"),
    "zip_compression": _e("The zip is compressed in a way Domovoi doesn't open",
                          "Zip it again with the normal compression setting." + _PLUGIN_ZIP, "plugins"),
    "zip_case_collision": _e("The zip has two files that differ only in capitals",
                             "They would overwrite each other on Windows." + _PLUGIN_ZIP, "plugins"),
    "zip_invalid": _e("That isn't a zip file Domovoi can read", "The file is damaged or not a zip." + _PLUGIN_ZIP,
                      "plugins"),
    "zip_reserved_name": _e("The zip has a file name Windows reserves",
                            "A name like CON or NUL can't be written on Windows." + _PLUGIN_ZIP, "plugins"),
    "zip_symlink": _e("The zip contains a link", "Plugins may not contain symbolic links." + _PLUGIN_ZIP, "plugins"),
    "zip_too_large": _e("The zip is too large", "It is over the size a plugin may be." + _PLUGIN_ZIP, "plugins"),
    "zip_too_many_entries": _e("The zip has too many files", "It is over the number a plugin may have." + _PLUGIN_ZIP,
                               "plugins"),
    # ── lists (web/backend/api/lists.py) ─────────────────────────────────
    "list_name_taken": _e(
        "There's already a list by that name",
        "Another list already answers to that name. To-do, todo and to do are one name, and so are "
        "shopping, grocery and groceries. Pick another name, or use the list you have.",
        "lists",
    ),
    "too_many_lists": _e(
        "That's as many lists as Domovoi keeps",
        "A household can keep up to 50 lists. Delete one you no longer use, then make the new one.",
        "lists",
    ),
    "list_full": _e(
        "That list is full",
        "A list holds up to 500 things. Clear the crossed-off ones, or delete some, then add again.",
        "lists",
    ),
    # ── recipes (1.6.0, web/backend/api/recipes.py, domovoi/recipes/) ────
    "no_recipe": _e(
        "Domovoi couldn't find a recipe on that page",
        "The page doesn't describe its recipe in the standard way recipe sites use, so there was "
        "nothing to read. Domovoi never makes a recipe up: press Type one in and copy it in yourself.",
        "recipes",
    ),
    "recipe_link_bad": _e(
        "That isn't a link Domovoi can open",
        "Paste the recipe page's whole address, starting with https://. Addresses with a name or "
        "password in them aren't opened.",
        "recipes",
    ),
    "recipe_link_not_public": _e(
        "That address isn't a public web page",
        "Domovoi only opens public web pages for recipes, never a device on your own network.",
        "recipes",
    ),
    "recipe_page_unreachable": _e(
        "The recipe page couldn't be reached",
        "The site didn't answer, or the internet is down. Check the link in a browser and try again.",
        "recipes",
    ),
    "recipe_page_error": _e(
        "The recipe site answered with an error",
        "The page may have moved or need a sign-in. Open it in a browser; if it works there, type "
        "the recipe in instead.",
        "recipes",
    ),
    "recipe_page_too_slow": _e(
        "The recipe page took too long to read",
        "Domovoi stops reading a page that takes too long. Try again, or type the recipe in.",
        "recipes",
    ),
    "recipe_page_too_large": _e(
        "The recipe page is too large",
        "Domovoi reads pages up to 3 MB. Type the recipe in instead.",
        "recipes",
    ),
    "recipe_invalid": _e(
        "Something in the recipe can't be saved",
        "The message says which part. Every recipe needs a name, and a link must start with http:// "
        "or https://.",
        "recipes",
    ),
    "recipe_too_long": _e(
        "Part of the recipe is too long",
        "A recipe holds up to 200 ingredients and 200 steps, each up to a few paragraphs. Shorten "
        "the part the message names.",
        "recipes",
    ),
    "recipe_empty": _e(
        "The recipe has no ingredients or steps",
        "Add at least one ingredient or step, one per line, then save.",
        "recipes",
    ),
    "too_many_recipes": _e(
        "That's as many recipes as Domovoi keeps",
        "A household can keep up to 2,000 recipes. Delete some you no longer use, then add the new one.",
        "recipes",
    ),
    # ── chat from away: setting it up on a phone (1.5.0) ─────────────────
    "away_off": _e(
        "Chat from away is turned off",
        "An admin turned Chat from away off for the house (Settings → System → Chat from away). "
        "Chat works at home as usual; an admin can turn it back on.",
        "chat",
    ),
    "guest": _e(
        "Only for household members' own phones",
        "This needs a phone that belongs to someone in the household. A guest's phone, or a shared "
        "screen (a kitchen tablet, say), can't use it. Claim the phone for its owner on Settings → "
        "Household → People, then try again.",
        "people",
    ),
    "received_item": _e(
        "This came from a friend's house",
        "Domovoi doesn't send on what a friend's house sent you, and doesn't open it in its own "
        "readers. If you want to keep and share it as yours, use Make my own copy on it first; the "
        "copy is yours to send.",
        "files",
    ),
    "lan_only": _e(
        "Set it up at home",
        "Chat from away is set up only on the home network. Connect the phone to your home Wi-Fi "
        "and try again from the app.",
        "chat",
    ),
    "bad_key": _e(
        "The phone's keys weren't accepted",
        "The app sent keys the house couldn't use. Turn Chat from away off and on again in the "
        "app's Settings; if it keeps happening, use Report a problem.",
        "chat",
    ),
    "device_key_required": _e(
        "This phone needs to register again",
        "The house couldn't tell which phone this is (its device key is missing or out of date). "
        "Open the app at home so it registers again, then set Chat from away up.",
        "chat",
    ),
    "bad_challenge": _e(
        "The app's setup request couldn't be signed",
        "The app asked the house to sign something it can't sign, so nothing was set up. Update "
        "the app, then set Chat from away up again; if it keeps happening, use Report a problem.",
        "chat",
    ),
    "identity_unavailable": _e(
        "The house can't confirm who it is right now",
        "The house couldn't read its own identity key, so it couldn't sign its answer and nothing "
        "was set up. Try again in a minute. If it keeps happening, restart Domovoi from "
        "Settings → System, or use Report a problem.",
        "chat",
    ),
    "starting": _e(
        "The house is still starting",
        "The house has just started and is still finishing its checks, so it didn't set up chat from "
        "away yet and nothing was changed. Try again in a few minutes.",
        "chat",
    ),
}


def lookup(code: str | None) -> ErrorHelp | None:
    return ERROR_CODES.get((code or "").strip())
