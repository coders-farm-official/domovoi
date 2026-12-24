"""The iPhone app's words against the Android app's Kotlin.

These were Swift tests (ios/Packages/DomovoiKit/Tests) that only compared
text across files: a constant the iPhone says, and the Kotlin literal it was
ported from. They read both from source here, so they run on Ubuntu in the
ordinary test job whenever either side changes (``swift_constants`` reads the
Swift). A sentence the Swift code puts together as it runs is still checked
in the Swift tests.

Each reader below is the Swift test's own, ported: they differ in what
counts as one string, and each keeps the guard that shows it can fail.

DB-free.
"""

from __future__ import annotations

import re
from functools import cached_property, lru_cache

from domovoi.tests.swift_constants import REPO, ios

KOTLIN = REPO / "android/app/src/main/java/com/domovoi/app"


def kotlin(name: str) -> str:
    return (KOTLIN / name).read_text(encoding="utf-8")


def literals(source: str, comment_in_gap: bool = False) -> list[tuple[str, bool]]:
    """Every string literal outside a comment, decoded, in order, each with
    whether only a ``+`` joins it to the one before."""
    out: list[tuple[str, bool]] = []
    i, n, previous_end = 0, len(source), None
    escapes = {"n": "\n", "t": "\t", "r": "\r"}
    while i < n:
        if source.startswith("//", i):
            end = source.find("\n", i)
            i = n if end < 0 else end
            continue
        if source.startswith("/*", i):
            end = source.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        if source[i] != '"':
            i += 1
            continue
        start = i
        if source.startswith('"""', i):
            end = source.find('"""', i + 3)
            end = n if end < 0 else end
            value, i = source[i + 3 : end], min(end + 3, n)
        else:
            chars: list[str] = []
            i += 1
            while i < n and source[i] != '"':
                if source[i] == "\\" and i + 1 < n:
                    after = source[i + 1]
                    if after == "u" and re.fullmatch(r"[0-9a-fA-F]{4}", source[i + 2 : i + 6]):
                        chars.append(chr(int(source[i + 2 : i + 6], 16)))
                        i += 6
                        continue
                    chars.append(escapes.get(after, after))
                    i += 2
                else:
                    chars.append(source[i])
                    i += 1
            value, i = "".join(chars), i + 1
        joins = False
        if previous_end is not None:
            gap = source[previous_end:start]
            if comment_in_gap:
                gap = "\n".join(line.split("//", 1)[0] for line in gap.split("\n"))
            joins = gap.strip() == "+"
        out.append((value, joins))
        previous_end = i
    return out


def joined(pieces: list[tuple[str, bool]]) -> set[str]:
    """Each complete string: literals joined only where the source adds them."""
    groups: list[str] = []
    for value, joins_previous in pieces:
        if joins_previous and groups:
            groups[-1] += value
        else:
            groups.append(value)
    return set(groups)


def has(where, *strings: str) -> None:
    assert not (missing := [s for s in strings if s not in where]), f"not in the Kotlin: {missing}"


def lacks(where, *strings: str) -> None:
    assert not (found := [s for s in strings if s in where]), f"in the Kotlin after all: {found}"


class Kotlin:
    """Some Kotlin files read as one vocabulary."""

    def __init__(self, names: tuple[str, ...], comment_in_gap: bool = False) -> None:
        self.names = names
        self.sources = [literals(kotlin(name), comment_in_gap) for name in names]

    @cached_property
    def whole_strings(self) -> set[str]:
        return set().union(*(joined(file) for file in self.sources))

    @cached_property
    def literals(self) -> set[str]:
        return {value for file in self.sources for value, _ in file}

    @cached_property
    def haystack(self) -> str:
        """Only for what is honestly a fragment. NUL between files."""
        return "".join("".join(v for v, _ in file) + "\0" for file in self.sources)

    @cached_property
    def source(self) -> str:
        return "\n".join(kotlin(name) for name in self.names)

    def whole(self, *strings: str) -> None:
        has(self.whole_strings, *strings)

    def whole_literal(self, *strings: str) -> None:
        has(self.literals, *strings)

    def piece(self, *strings: str) -> None:
        has(self.haystack, *strings)

    says = piece

    def around(self, *rendered: str) -> None:
        """A rendered string with U+0001 where its values go: every piece of 8
        characters or more is in the Kotlin."""
        for string in rendered:
            pieces = [p for p in string.split("\x01") if len(p) >= 8]
            assert pieces, f"nothing long enough to check in {string!r}"
            self.piece(*pieces)


class News(Kotlin):
    """The News reader: single whole literals, and the source itself."""

    def says(self, *strings: str) -> None:  # type: ignore[override]
        self.whole_literal(*strings)

    def source_has(self, *strings: str) -> None:
        has(self.source, *strings)


class Alerts(Kotlin):
    def whole(self, *strings: str) -> None:
        self.whole_literal(*strings)


@lru_cache(maxsize=None)
def kotlin_shell() -> Kotlin:
    return Kotlin(
        tuple(
            f"ui/shell/{n}.kt"
            for n in ("AppShell", "ServerPicker", "IdentityChanged", "ShellMode", "TokenTroubleScreen",
                      "ContainerBanner", "RouteNotes", "ForgetServer")
        )
        + tuple(
            f"ui/screens/settings/{n}.kt"
            for n in ("SettingsScreen", "PairingScreen", "PhoneBarPanel", "LocalSettingsScreen",
                      "DeveloperOptionsSection", "ConnectionPanel", "KeepVoiceHistoryPanel")
        )
        + ("alerts/ContainerIncidents.kt",)
        + tuple(f"ui/screens/home/{n}.kt" for n in ("HomeSections", "HomeModels", "HomeScreen", "HealthChecks"))
        + ("ui/components/Format.kt", "ui/screens/home/HomeIo.kt", "ui/screens/home/HomeUpdateNotice.kt")
        + tuple(
            f"ui/screens/chat/{n}.kt"
            for n in ("ChatPlace", "ChatHome", "ChatScreen", "ChatErrors", "AiOffRefusal", "ServerChatPlace",
                      "ChatPrivacy")
        )
        + ("ui/screens/people/ThisPhone.kt", "listens/ListeningHistory.kt"),
        comment_in_gap=True,
    )


@lru_cache(maxsize=None)
def kotlin_chat_more() -> Kotlin:
    return Kotlin(
        tuple(
            f"ui/screens/chat/{n}.kt"
            for n in ("ChatScreen", "ChatDocsUi", "ChatPhotoPlan", "ChatMessageActions", "DraftUi",
                      "ServerDrafts", "SpeakerMarker", "VoiceView", "VoiceTurn")
        )
        + tuple(f"ui/screens/assistant/{n}.kt" for n in ("LookupUi", "ReplyReportPanes", "AssistantChat"))
        + ("assistant/ReplyReport.kt", "assistant/docs/DocHeadsUp.kt", "assistant/lookup/LookupRules.kt",
           "assistant/docs/DocExtract.kt", "ui/screens/chat/ChatErrors.kt")
    )


@lru_cache(maxsize=None)
def kotlin_health() -> Kotlin:
    return Kotlin(("ui/screens/containers/ContainersScreen.kt", "alerts/ContainerIncidents.kt",
                   "ui/screens/containers/IncidentAdmin.kt"))


@lru_cache(maxsize=None)
def kotlin_news() -> News:
    return News(("ui/screens/news/NewsScreen.kt", "ui/screens/news/NewsDetail.kt", "net/ApiClient.kt",
                 "ui/components/LinkScheme.kt"))


@lru_cache(maxsize=None)
def kotlin_alerts() -> Alerts:
    return Alerts(("alerts/FireModels.kt", "alerts/HelpDeliveries.kt", "alerts/HelpNotifier.kt",
                   "alerts/ContainerIncidents.kt", "ui/screens/home/HomeSections.kt"))


class ChatPhone:
    """The phone's own chat: the raw files, a whole literal being one with its
    quotes on."""

    chat_place = property(lambda self: kotlin("ui/screens/chat/ChatPlace.kt"))
    chat_home = property(lambda self: kotlin("ui/screens/chat/ChatHome.kt"))
    assistant_chat = property(lambda self: kotlin("ui/screens/assistant/AssistantChat.kt"))
    phone_chat_place = property(lambda self: kotlin("ui/screens/assistant/PhoneChatPlace.kt"))
    controller = property(lambda self: kotlin("assistant/AssistantController.kt"))
    chat_titles = property(lambda self: kotlin("assistant/ChatTitles.kt"))
    persona = property(lambda self: kotlin("assistant/Persona.kt"))
    chat_export = property(lambda self: kotlin("assistant/ChatExport.kt"))

    def literal(self, source: str, *strings: str) -> None:
        has(source, *(f'"{s}"' for s in strings))

    def says(self, source: str, *strings: str) -> None:
        has(source, *strings)


def kotlin_chat_phone() -> ChatPhone:
    return ChatPhone()


class AiSettings:
    """Adjacent ``"…" + "…"`` joined first, then every literal."""

    @staticmethod
    def _literals(name: str) -> set[str]:
        return {value for value, _ in literals(re.sub(r'"\s*\+\s*"', "", kotlin(name)))}

    chat_panel = cached_property(lambda self: self._literals("ui/screens/settings/ChatSettingsPanel.kt"))
    settings_screen = cached_property(lambda self: self._literals("ui/screens/settings/SettingsScreen.kt"))
    heads_up_store = cached_property(lambda self: self._literals("assistant/docs/HeadsUpStore.kt"))

    def whole(self, where: set[str], *strings: str) -> None:
        has(where, *strings)


@lru_cache(maxsize=None)
def kotlin_ai_settings() -> AiSettings:
    return AiSettings()


# --- the guards: each reader read its files, and can fail ------------------


def test_every_kotlin_file_contributes_strings() -> None:
    for reader in (kotlin_shell(), kotlin_chat_more(), kotlin_health(), kotlin_news(), kotlin_alerts()):
        empty = [name for name, found in zip(reader.names, reader.sources) if not found]
        assert not empty, f"no string literals at all: {empty}"
    assert len(kotlin_shell().haystack) > 5_000, "far smaller than measured"
    assert len(kotlin_chat_more().whole_strings) > 500
    has(kotlin_chat_more().whole_strings, "hold to talk")
    ai = kotlin_ai_settings()
    assert ai.chat_panel and ai.settings_screen and ai.heads_up_store
    has(ai.chat_panel, "off", "on")
    lacks(ai.chat_panel, "Domovoi says first when a task is one it is measured to be weak at ")
    phone = kotlin_chat_phone()
    for name in ("chat_place", "chat_home", "assistant_chat", "phone_chat_place", "controller", "chat_titles",
                 "persona", "chat_export"):
        assert getattr(phone, name), name


def test_the_shell_reader_rejects_a_shortened_string() -> None:
    """A string cut at either end is not a whole one, though plain containment
    would accept it (the second sentence of a literal, a ``+``-joined last
    clause, the front of a sentence)."""
    k = kotlin_shell()
    for whole, cut in (
        (ios("ShellStrings.localSettingsSub"), "This phone's voice and its problem reports."),
        (ios("ShellStrings.pairExplanation"),
         "This Domovoi asks devices to prove they belong to the household before they can change anything."),
        (ios("ShellStrings.settingsSub"), "in groups. Search to jump straight to a setting."),
    ):
        has(k.whole_strings, whole)
        lacks(k.whole_strings, cut)
        has(k.haystack, cut)


def test_the_readers_can_fail() -> None:
    lacks(
        kotlin_shell().haystack,
        "not on wifi - join your home network",
        "checking...",
        "no server yet • pick one below",
        'nothing matches "',
        "|domovoi / local media",
        "Welcome to Domovoi! Let's get you set up.",
    )
    lacks(kotlin_alerts().haystack, "Timer done - ", "Timer alerts are off on this telephone")
    lacks(kotlin_alerts().literals, "Timer alerts are off")
    lacks(
        kotlin_chat_more().whole_strings,
        "this summary was interrupted - carry on?",
        "reading the draft...",
        "a newer version came in meanwhile",
        "May I look this up online",
        "internet on for this",
        "don't warn me about this again.",
    )
    lacks(
        kotlin_health().whole_strings,
        "last 24 hours • resolved and cleared",
        "an admin acknowledges or clears these on the dashboard's Settings -> Health",
        "everything checked looks fine.",
        "Updates, disk space, rooms waiting for approval",
    )
    lacks(
        kotlin_news().literals,
        "topic added - discovering feeds...",
        "No feeds yet - discovery found none; add one below.",
        "Categories give broad coverage",
    )


# --- words with a value in the middle, and lists ----------------------------

# Where the Swift code puts a value into a sentence.
V = "\x01"


def test_shell_sentences_around_their_values() -> None:
    kotlin_shell().around(
        f'It calls itself "{V}". ',
        V + " everywhere: some chats may be missing",
        "archived · " + V,
        'Delete "' + V + '"? ' + V + " This can't be undone.",
        "couldn't try again: " + V,
        "Pictures need the vision model " + V + ", which isn't installed on this Domovoi. "
        "An admin can install it in Settings → Models, or pick another vision model there.",
    )


def test_shell_heads_and_the_share_header() -> None:
    k = kotlin_shell()
    k.whole(ios("ChatStrings.shareHeader") + "\n")  # the Kotlin's literal carries its newline
    k.says(
        ios("HomeTimerStrings.done") + ios("HomeTimerStrings.middot"),
        ios("HomeTimerStrings.reminder") + ios("HomeTimerStrings.middot"),
    )


def test_news_no_people_sub() -> None:
    k = kotlin_news()
    if "enroll a speaker on the people page first" in k.source:
        assert ios("NewsStrings.noPeopleSub") == "enroll a speaker under People in Settings first"
    else:
        k.says(ios("NewsStrings.noPeopleSub"))


def test_ai_settings_kind_words_and_lists() -> None:
    k = kotlin_ai_settings()
    store = kotlin("assistant/docs/HeadsUpStore.kt")
    words = ios("AiSettingsHeadsUpKinds.words")
    assert len(words) == 8
    for key, word in words.items():
        k.whole(k.heads_up_store, word)
        assert f'"{key}" to "{word}"' in store, f"KIND_WORDS does not pair {key} with {word}"
    kinds = ios("AiSettingsHeadsUpKinds.kinds")
    heads_up = kotlin("assistant/docs/DocHeadsUp.kt")
    for name, part in (("DOC_KINDS", kinds[:6]), ("PICTURE_KINDS", kinds[-2:])):
        assert "listOf(" + ", ".join(f'"{key}"' for key in part) + ")" in heads_up, f"{name} is not {part}"
    # The toast Android needs for a phone with no browser: still its wording.
    assert "no browser found to open the dashboard" in k.settings_screen


# --- the chat's words, every one the port carries ---------------------------

CHAT_MORE_PORTED = """
sources sourceReadNotCited stop jobInterrupted mayILookThisUp mayIReadThisPage allowOnce allowInThisChat notNow
verbLookItUp internetOff internetAlwaysOn internetOnForThisChat internetAskFirst verbChangeIt headsUp neverWarn
chooseAnother verbHeadsUp changes edited firstDraft open save share edit cancel backToTheChat readAloud saveACopyTo
more newerVersionCameIn readingTheDraft anotherDevice draft exportFallbackTitle saveWhere verbSave verbShare
voiceNotRecognized spokenNotRecognized someoneItKnows talk listening releaseToCancel thinking pressToStop holdToTalk
askedYouSomething stillAnsweringTheLastOne holdTheButtonWhileYouTalk didntCatchThat microphoneNeeded verbVoice
voiceBusyFallback voiceTooLongFallback reportThisReply reportTitle reportYourQuestion reportYourQuestionSpoken
reportTheReply reportWritten reportApp reportYourNote reportNotePlaceholder reportNoQuestion reportEmptyReply
reportUnknownModel reportOnTheHomeServer reportHeading reportSubject reportShareLabel reportEmailLabel reportSent
reportNoApp reportFailed uploadTooLarge verbUpload verbCarryOn verbStop chipHintOff chipHintOn reportExplains
notAPicture uploadNotAPicture
""".split()

# Deliberately not Android's words (design-notes/ios, IOS-ONLY-STRINGS.md).
CHAT_MORE_IOS_ONLY = (
    "chipHintAlways", "chipHintNever", "latest", "reportShareExplains", "couldNotShareIt",
    "theSentenceTheReplyUsed", "pictureDidntLoad",
)


def test_chat_more_every_plain_string_is_the_kotlins_own() -> None:
    assert len(CHAT_MORE_PORTED) == 85, "a string added to the port is checked here too"
    k = kotlin_chat_more()
    for name in CHAT_MORE_PORTED:
        assert ios(f"ChatMoreStrings.{name}") in k.whole_strings, name


def test_chat_more_what_the_chat_takes_is_the_kotlins_three_pieces() -> None:
    documents = "PDF, Word (.docx), OpenDocument (.odt), Excel (.xlsx), CSV, text or markdown"
    accepts = ios("ChatMoreStrings.chatAccepts")
    prefix = accepts[: -(len(documents) + 1)]
    kotlin_chat_more().whole(prefix, documents)
    assert accepts == prefix + documents + "."


def test_chat_more_the_ios_only_wordings_are_not_ports() -> None:
    assert len(CHAT_MORE_IOS_ONLY) == 7, "IOS-ONLY-STRINGS.md lists these seven and no others"
    for name in CHAT_MORE_IOS_ONLY:
        ours = ios(f"ChatMoreStrings.{name}")
        assert ours, name
        lacks(kotlin_chat_more().whole_strings, ours)


# --- the admin cards --------------------------------------------------------

ADMIN_CARDS = {
    "settings/AdminDeletes.kt": ("AdminDeleteWords", "upkeepHeld upkeepOrPhone filesOrPhone blocksTitle blocksSub "
                                 "queueNone filesNone liftedWhere"),
    "people/PeopleAdmin.kt": ("PeopleAdminWords", "editOrPhone rename forget newName"),
    "printing/PrinterAdmin.kt": ("PrinterAdminWords", "adminLineOrPhone rename remove name"),
    # Not `restart` and `upgrade`: 1.5.0 takes the dashboard's "Restart
    # satellite" / "Upgrade satellite", which the Swift tests pin.
    "satellites/SatAdmin.kt": ("RoomAdminWords", "maintenanceOrPhone configOrPhone configEdit advancedOnDashboard "
                               "save undo"),
    "settings/ServerUpdate.kt": ("ServerUpdateWords", "title sub buildLineOrPhone check update restartApply restart"),
}


def test_the_admin_cards_say_the_kotlins_words() -> None:
    for file, (holder, names) in ADMIN_CARDS.items():
        flat = re.sub(r'" \+\n\s*"', "", kotlin(f"ui/screens/{file}"))
        for name in names.split():
            words = ios(f"{holder}.{name}")
            assert f'"{words}"' in flat, f"{holder}.{name}: {words!r} is not in {file}"


# --- the plain words, screen by screen --------------------------------------


def test_shell_the_chrome_says_what_android_says() -> None:
    k = kotlin_shell()
    k.whole(
        ios("ShellStrings.awayTitle"),
        ios("ShellStrings.lookingTitle"),
        ios("ShellStrings.onThisPhoneTitle"),
        ios("ShellStrings.localTitleSpacing"),
        ios("ShellStrings.lookingCoverLine"),
        ios("ShellStrings.connectPill"),
        ios("ShellStrings.switchServer"),
        ios("ShellStrings.statusAvailable"),
        ios("ShellStrings.statusOffline"),
        ios("ShellStrings.statusLive"),
        ios("ShellStrings.homeCrumb"),
        ios("ShellStrings.unverified"),
        ios("ShellStrings.drawerWorkspace"),
        ios("ShellStrings.drawerSystem"),
        ios("ShellStrings.themeLabel"),
        ios("ShellStrings.homeLabel"),
        ios("ShellStrings.bannerDetails"),
        ios("ShellStrings.bannerDetailsLabel"),
        ios("ShellStrings.adminAttention"),
        ios("ShellStrings.badgeOverflow"),
    )


def test_shell_the_platform_is_the_one_word_that_differs() -> None:
    k = kotlin_shell()
    k.whole("/ android")
    lacks(k.haystack, "/ iphone")


def test_shell_the_picker_says_what_android_says() -> None:
    k = kotlin_shell()
    k.whole(
        ios("ShellStrings.notOnWifi"),
        ios("ShellStrings.noDomovoisFound"),
        ios("ShellStrings.domovois"),
        ios("ShellStrings.rescan"),
        ios("ShellStrings.addManually"),
        ios("ShellStrings.manualPlaceholder"),
        ios("ShellStrings.add"),
        ios("ShellStrings.checking"),
        ios("ShellStrings.connected"),
        ios("ShellStrings.selected"),
        ios("ShellStrings.use"),
        ios("ShellStrings.forget"),
        ios("ShellStrings.unnamedServer"),
    )


def test_shell_the_connection_dialog_says_what_android_says() -> None:
    k = kotlin_shell()
    k.whole(
        ios("ShellStrings.connectionTitle"),
        ios("ShellStrings.thisPhone"),
        ios("ShellStrings.thisPhoneSub"),
        ios("ShellStrings.inUse"),
        ios("ShellStrings.close"),
    )
    k.says("use ")


def test_shell_the_start_up_lines_say_what_android_says() -> None:
    k = kotlin_shell()
    k.whole(ios("ShellStrings.lookingCoverLine"))


def test_shell_the_identity_changed_banner_says_what_android_says() -> None:
    k = kotlin_shell()
    k.says("This looks like a different Domovoi, or it was reinstalled. ")
    k.whole(
        "the identity this phone trusted, so this phone sent it nothing and is showing its own media. ",
        "If you reinstalled Domovoi or moved it to a new machine, trust it again. ",
        "If you're away from home, don't.",
        "If you replaced the server, forget it (the X next to it in the server list, or under ",
        "Settings → Phones & browsers → Trusted servers), then trust and pair it again.",
    )


def test_shell_the_trust_again_dialog_says_what_android_says() -> None:
    k = kotlin_shell()
    k.whole(ios("trustAgainButton"), ios("trustAgainTitle"), ios("trustAgainNo"), ios("trustAgainYes"))


def test_shell_the_trust_dialog_says_what_android_says() -> None:
    k = kotlin_shell()
    k.whole(
        ios("ShellStrings.trustTitle"),
        ios("ShellStrings.trustCancel"),
        ios("ShellStrings.trustConfirm"),
        "Check that this address is your Domovoi before you continue: the app will load the screens this server advertises and send it your requests. Nothing is saved until you confirm.",
        " The identity above should match Settings → About & updates on the dashboard; trusting pins it, and the household token goes out only after the server proves it holds that key.",
        " This server offers no identity (an older web backend), so nothing can be pinned: the app will not be able to tell it from another server at the same address.",
    )


def test_shell_the_token_trouble_card_says_what_android_says() -> None:
    k = kotlin_shell()
    k.whole_literal(
        "Paste the household token to pair again. An admin finds it on the dashboard under ",
        "Settings → Phones & browsers → Household token.",
        "If the household token changed, paste the new one now: it is tried when the wait is over. ",
    )
    k.says(
        "Domovoi still wants this phone to wait ",
        " after the wrong token, so the new one is tried when that is over.",
    )
    k.whole(
        " If a browser on this phone has the dashboard open from before, close that tab or pair it again too: it still sends the old token.",
        ios("ShellStrings.pairAgain"),
        ios("ShellStrings.pairedAgainToast"),
        ios("ShellStrings.tryOldTokenAgain"),
        ios("ShellStrings.tryingOldTokenToast"),
        ios("ShellStrings.useThisPhonesMedia"),
    )


def test_shell_the_pairing_screen_says_what_android_says() -> None:
    k = kotlin_shell()
    k.whole(
        ios("ShellStrings.pairTitle"),
        ios("ShellStrings.pairExplanation"),
        ios("ShellStrings.pairHint"),
        ios("ShellStrings.notNow"),
        ios("ShellStrings.pairedToast"),
        ios("ShellStrings.householdTokenField"),
        ios("ShellStrings.pair"),
        ios("ShellStrings.replace"),
    )


def test_shell_the_settings_index_says_what_android_says() -> None:
    k = kotlin_shell()
    k.whole(
        ios("ShellStrings.settingsTitle"),
        ios("ShellStrings.settingsSub"),
        ios("ShellStrings.settingsSearchPlaceholder"),
        ios("ShellStrings.allSettings"),
        ios("ShellStrings.onTheDashboard"),
        ios("ShellStrings.onTheDashboardSub"),
        ios("ShellStrings.openOnTheDashboard"),
        ios("ShellStrings.noServerForDashboard"),
        ios("ShellStrings.noBrowserForDashboard"),
        ios("ShellStrings.localSettingsSub"),
        ios("ShellStrings.localSettingsButton"),
        ios("ShellStrings.aboutThisApp"),
        ios("ShellStrings.back"),
    )


def test_shell_the_no_match_line_uses_curly_quotes() -> None:
    k = kotlin_shell()
    k.says("nothing matches “")


def test_shell_the_phone_bar_panel_says_what_android_says() -> None:
    k = kotlin_shell()
    k.whole(
        ios("ShellStrings.phoneBarTitle"),
        ios("ShellStrings.alwaysFirst"),
        ios("ShellStrings.defaultBar"),
        ios("ShellStrings.barIsFull"),
        ios("ShellStrings.addToTheBar"),
        ios("ShellStrings.fiveTabsAtMost"),
        ios("ShellStrings.sharedScreenNote"),
        "phone bar back to ",
    )
    k.says("move ", " left", " right")


def test_shell_the_hidden_route_placeholders_say_what_android_says() -> None:
    k = kotlin_shell()
    k.says(" is turned off", " isn't available")


def test_shell_keep_voice_history_says_what_the_kotlin_says() -> None:
    k = kotlin_shell()
    k.whole(
        ios("KeepVoiceHistory.valueLabel"),
        ios("KeepVoiceHistory.adminChangesIt"),
        ios("KeepVoiceHistory.unpaired"),
        ios("KeepVoiceHistory.olderServer"),
        ios("KeepVoiceHistory.dashboard"),
    )


def test_shell_the_toasts_say_what_android_says() -> None:
    k = kotlin_shell()
    k.says("forgot ", "pinned ")
    k.whole(
        ios("ShellStrings.noLongerPaired"),
        ios("ShellStrings.serverSaved"),
        ios("ShellStrings.couldNotSwitch"),
        ios("ShellStrings.nameCannotBeBlank"),
        ios("ShellStrings.thisPhoneIsNobodysNow"),
        ios("ShellStrings.listeningAsHousehold"),
        ios("ShellStrings.listenerHousehold"),
        ios("ShellStrings.nobodyInParticular"),
        ios("ShellStrings.phoneBelongsToCard"),
        ios("ShellStrings.phoneBelongsToCardSub"),
        ios("ShellStrings.listeningAsCardSub"),
        ios("ShellStrings.sharedScreenIsNobodys"),
        ios("ShellStrings.pairedToast"),
    )


def test_shell_phones_and_browsers_says_what_android_says() -> None:
    k = kotlin_shell()
    k.whole(
        ios("ShellStrings.serverCard"),
        ios("ShellStrings.householdTokenCard"),
        ios("ShellStrings.trustedServersCard"),
        ios("ShellStrings.serverCardSub"),
        ios("ShellStrings.householdTokenCardSub"),
        ios("ShellStrings.trustedServersCardSub"),
        ios("ShellStrings.notConnected"),
        ios("ShellStrings.serverURLPlaceholder"),
        ios("ShellStrings.saveAndReconnect"),
        ios("ShellStrings.paired"),
        ios("ShellStrings.notPaired"),
        ios("ShellStrings.pairedExplanation"),
        ios("ShellStrings.forgetTheToken"),
        ios("ShellStrings.identityLabel"),
        ios("ShellStrings.pinThisIdentity"),
        ios("ShellStrings.identityNotPinnedYet"),
        ios("ShellStrings.noTrustedServersYet"),
        ios("forgetServerTitle"),
        ios("forgetServerCancel"),
        ios("forgetServerConfirm"),
    )


def test_shell_the_forget_confirmation_says_what_android_says() -> None:
    k = kotlin_shell()
    k.whole_literal(
        "\nnot proved on this network yet",
        "\nit still proves that key — forgetting is not needed for identity's sake",
    )


def test_shell_the_two_ios_only_sentences_are_not_in_the_kotlin() -> None:
    k = kotlin_shell()
    lacks(k.haystack,
        ios("IOSOnlyStrings.localNetworkDenied"),
        ios("IOSOnlyStrings.noAddressYet"),
        ios("IOSOnlyStrings.attentionStale"),
    )


def test_shell_the_home_header_says_what_the_kotlin_says() -> None:
    k = kotlin_shell()
    k.whole(
        ios("HomeHeaderStrings.live"),
        ios("HomeHeaderStrings.notLive"),
        ios("HomeHeaderStrings.explainLive"),
        ios("HomeHeaderStrings.explainUnpaired"),
        ios("HomeHeaderStrings.explainDown"),
        ios("HomeHeaderStrings.pairLink"),
        ios("HomeHeaderStrings.countsSeparator"),
        ios("HomeHeaderStrings.defaultName"),
    )


def test_shell_the_health_checks_say_what_the_kotlin_says() -> None:
    k = kotlin_shell()
    k.whole(
        ios("HealthStrings.waiting"),
        ios("HealthStrings.unread"),
        ios("HealthStrings.answering"),
        ios("HealthStrings.coreDown"),
        ios("HealthStrings.dbDown"),
        ios("HealthStrings.sttReady"),
        ios("HealthStrings.sttOff"),
        ios("HealthStrings.sttFallback"),
        ios("HealthStrings.sttUnreported"),
        ios("HealthStrings.noRoomsYet"),
        ios("HealthStrings.none"),
        ios("HealthStrings.everyScreenIsShowing"),
        ios("HealthStrings.noneInstalled"),
        ios("HealthStrings.noneStuck"),
        ios("HealthStrings.acqCoreAway"),
        ios("HealthStrings.oneRequestWaiting"),
        ios("HealthStrings.containersFine"),
        ios("HealthStrings.adminAttention"),
        ios("HealthStrings.tampering"),
        ios("HealthStrings.containerNeedsAttention"),
    )
    k.says(ios("HealthStrings.containersNeedAttentionSuffix"))


def test_shell_the_four_interpolated_tails_are_the_kotlins_tails() -> None:
    k = kotlin_shell()
    k.says(
        ios("HealthStrings.isOfflineSuffix"),
        ios("HealthStrings.wasSetUpSuffix"),
        ios("HealthStrings.allWorkingSuffix"),
        ios("HealthStrings.manyRequestsSuffix"),
    )


def test_shell_the_attention_card_says_what_the_kotlin_says() -> None:
    k = kotlin_shell()
    k.whole(
        ios("HomeAttentionStrings.title"),
        ios("HomeAttentionStrings.summaryLine"),
        ios("HomeAttentionStrings.checking"),
    )
    lacks(k.whole_strings, ios("HomeAttentionStrings.stale"))


def test_shell_the_update_notice_says_what_the_kotlin_says() -> None:
    k = kotlin_shell()
    k.whole(
        ios("HomeUpdateNoticeStrings.restarting"),
        ios("HomeUpdateNoticeStrings.adminCanInstall"),
        ios("HomeUpdateNoticeStrings.update"),
    )


def test_shell_the_more_label_is_the_kotlins_more_label() -> None:
    k = kotlin_shell()
    k.says(" more")


def test_shell_the_relative_times_say_what_the_kotlin_says() -> None:
    k = kotlin_shell()
    k.whole("just now", "—")
    k.says("m ago", "h ago", "d ago", "MMM d, yyyy")


def test_shell_the_timers_section_says_what_the_kotlin_says() -> None:
    k = kotlin_shell()
    k.whole(
        ios("HomeTimerStrings.title"),
        ios("HomeTimerStrings.noRoom"),
        ios("HomeTimerStrings.reminder"),
        ios("HomeTimerStrings.timer"),
        ios("HomeTimerStrings.cancel"),
        ios("HomeTimerStrings.cancelling"),
    )


def test_shell_the_rooms_section_says_what_the_kotlin_says() -> None:
    k = kotlin_shell()
    k.whole(
        ios("HomeRoomStrings.title"),
        ios("HomeRoomStrings.stopAll"),
        ios("HomeRoomStrings.stopping"),
        ios("HomeRoomStrings.roomsUnavailableDBDown"),
        ios("HomeRoomStrings.couldNotLoadRooms"),
        ios("HomeRoomStrings.noRoomsYet"),
        ios("HomeRoomStrings.setUpARoom"),
        ios("HomeRoomStrings.ungrouped"),
        ios("HomeRoomStrings.lastKnown"),
        ios("HomeRoomStrings.playing"),
        ios("HomeRoomStrings.paused"),
        ios("HomeRoomStrings.waiting"),
        ios("HomeRoomStrings.offline"),
        ios("HomeRoomStrings.quiet"),
        ios("HomeRoomStrings.notConnectedYet"),
        ios("HomeRoomStrings.neverConnected"),
        ios("HomeRoomStrings.unknownSong"),
        ios("HomeRoomStrings.screenStopped"),
        ios("HomeRoomStrings.weakWifi"),
    )
    k.says(
        ios("HomeRoomStrings.lastSeenPrefix"),
        ios("HomeRoomStrings.inCallWithPrefix"),
        ios("HomeRoomStrings.middot"),
        ios("HomeRoomStrings.roomsQuestionSuffix"),
    )


def test_shell_the_other_home_sections_say_what_the_kotlin_says() -> None:
    k = kotlin_shell()
    k.whole(
        ios("HomeAnnounceStrings.title"),
        ios("HomeAnnounceStrings.noRoomsOnline"),
        ios("HomeAnnounceStrings.placeholder"),
        ios("HomeAnnounceStrings.send"),
        ios("HomeAnnounceStrings.announceInEveryRoom"),
        ios("HomeTodayStrings.today"),
        ios("HomeTodayStrings.calendar"),
        ios("HomeTodayStrings.tomorrow"),
        ios("HomeTodayStrings.busy"),
        ios("HomeTodayStrings.now"),
        ios("HomeTodayStrings.calendarUnavailable"),
        ios("HomeTodayStrings.title"),
        ios("HomeTodayStrings.calendarEmpty"),
        ios("HomeTodayStrings.allDay"),
        ios("HomeTodayStrings.noTitle"),
        ios("HomeFirstRunStrings.trySaying"),
        ios("HomeFirstRunStrings.startHere"),
        ios("homeHintFallback"),
        ios("HomeEverythingStrings.title"),
        ios("HomeEverythingStrings.editTheBar"),
    )
    k.says(
        ios("HomeFirstRunStrings.openQuote"),
        ios("HomeFirstRunStrings.closeQuote"),
        ios("HomeStatusStrings.onlineSuffix"),
        ios("HomeStatusStrings.offlineSuffix"),
        ios("HomeStatusStrings.waitingSuffix"),
        ios("HomeStatusStrings.playingSuffix"),
    )
    lacks(k.haystack, "\"$phrase\"")


def test_shell_the_home_toasts_say_what_the_kotlin_says() -> None:
    k = kotlin_shell()
    k.whole(
        ios("HomeToastStrings.typeAMessageFirst"),
        ios("HomeToastStrings.noRoomsConnected"),
        ios("HomeToastStrings.alreadyFinished"),
        ios("HomeToastStrings.noRoomsAccepted"),
    )
    k.says(
        ios("HomeToastStrings.room"),
        ios("HomeToastStrings.cancelledPrefix"),
        ios("HomeToastStrings.stoppedPrefix"),
        ios("HomeToastStrings.ofSeparator"),
        ios("HomeToastStrings.roomsSuffix"),
        ios("HomeToastStrings.middot"),
        ios("HomeToastStrings.broadcastPartialPrefix"),
        ios("HomeToastStrings.reachedPrefix"),
        ios("HomeToastStrings.broadcastedToPrefix"),
    )
    k.around(
        "cancelled \u0001",
        "stopped \u0001 of \u0001 rooms · \u0001",
        "broadcast partial — \u0001 reached (\u0001)",
        "broadcasted to \u0001",
    )
    lacks(k.haystack, "no rooms connected - nothing to broadcast to", "broadcast partial - ", "broadcast to ")


def test_shell_the_chat_list_says_what_the_kotlin_says() -> None:
    k = kotlin_shell()
    k.whole(
        ios("ChatStrings.title"),
        ios("ChatStrings.subtitle"),
        ios("ChatStrings.newChat"),
        ios("ChatStrings.searchHint"),
        ios("ChatStrings.composerHint"),
        ios("ChatStrings.send"),
        ios("ChatStrings.openRow"),
        ios("ChatStrings.rowActions"),
        ios("ChatStrings.pinnedMark"),
        ios("ChatStrings.usedInternetMark"),
        ios("ChatStrings.noChatsYet"),
        ios("ChatStrings.noChatsMatch"),
        ios("ChatStrings.noArchivedChats"),
        ios("ChatStrings.searchFailed"),
        ios("ChatStrings.noMessagesYet"),
        ios("ChatStrings.archived"),
        ios("ChatStrings.backToChats"),
    )


def test_shell_the_chat_actions_and_dialogs_say_what_the_kotlin_says() -> None:
    k = kotlin_shell()
    k.whole(
        ios("ChatStrings.actionRename"),
        ios("ChatStrings.actionPin"),
        ios("ChatStrings.actionUnpin"),
        ios("ChatStrings.actionArchive"),
        ios("ChatStrings.actionUnarchive"),
        ios("ChatStrings.actionShare"),
        ios("ChatStrings.actionDelete"),
        ios("ChatStrings.actionTryAgain"),
        ios("ChatStrings.swipeMoveBack"),
        ios("ChatStrings.deleteTitle"),
        ios("ChatStrings.deleteConfirm"),
        ios("ChatStrings.serverDeleteNote"),
        ios("ChatStrings.renameTitle"),
        ios("ChatStrings.renameField"),
        ios("ChatStrings.renameSave"),
        ios("ChatStrings.renameCancel"),
        ios("ChatStrings.archivedToast"),
        ios("ChatStrings.movedBackToast"),
    )


def test_shell_the_chat_conversation_says_what_the_kotlin_says() -> None:
    k = kotlin_shell()
    k.whole(
        ios("ChatStrings.windowNote"),
        ios("ChatStrings.thisPhone"),
        ios("ChatStrings.shareYou"),
        ios("ChatStrings.shareDomovoi"),
        ios("ChatStrings.verbDelete"),
        ios("ChatStrings.verbRename"),
        ios("ChatStrings.verbArchive"),
        ios("ChatStrings.verbMoveBack"),
        ios("ChatStrings.verbSend"),
        ios("ChatStrings.verbNewChat"),
        ios("ChatStrings.verbTryAgain"),
        ios("aiChatOffText"),
        ios("aiOffDetail"),
        ios("aiOffRefusal"),
    )


def test_shell_chats_three_own_strings_are_not_in_the_kotlin_at_all() -> None:
    k = kotlin_shell()
    lacks(k.haystack,
        ios("ChatStrings.verbOpenChat"),
        ios("ChatStrings.emptyHint"),
        "the server wouldn't answer this",
    )
    has(k.haystack, "attach an image")


def test_chat_phone_the_chips() -> None:
    k = kotlin_chat_phone()
    k.literal(k.chat_place,
        ios("AssistantStrings.chipPhone"),
        ios("AssistantStrings.chipServer"),
        ios("AssistantStrings.chipServerShared"),
        ios("AssistantStrings.awayLine"),
        ios("AssistantStrings.localChosenLine"),
    )


def test_chat_phone_the_picker_label_and_the_two_subtitles() -> None:
    k = kotlin_chat_phone()
    k.literal(k.chat_home,
        ios("AssistantStrings.runsLabel"),
        ios("AssistantStrings.subtitleBoth"),
        ios("AssistantStrings.subtitlePhoneOnly"),
        ios("AssistantStrings.emptyHintPhone"),
    )


def test_chat_phone_the_empty_chats_title_and_the_marks_on_a_reply() -> None:
    k = kotlin_chat_phone()
    k.literal(k.assistant_chat,
        ios("AssistantStrings.askAnything"),
        ios("AssistantStrings.stopped"),
        ios("AssistantStrings.copy"),
    )


def test_chat_phone_the_delete_confirmation_is_the_phones_and_not_the_houses() -> None:
    k = kotlin_chat_phone()
    k.says(k.phone_chat_place, "is deleted from this phone. This can't be undone.")


def test_chat_phone_clear_all() -> None:
    k = kotlin_chat_phone()
    k.literal(k.assistant_chat, ios("AssistantStrings.clearAllTitle"), ios("AssistantStrings.clearAllConfirm"))
    k.says(k.assistant_chat, "Deletes every conversation kept on this phone (", "). This can't be undone.")


def test_chat_phone_the_failure_sentences_are_the_controllers_own() -> None:
    k = kotlin_chat_phone()
    k.says(k.controller, "The model stopped: ", "The model could not start: ")
    k.literal(k.controller, ios("AssistantStrings.cutOff"))


def test_chat_phone_the_share_header_is_this_phones() -> None:
    k = kotlin_chat_phone()
    k.says(k.chat_export, "Chat with Domovoi on this phone, ")


def test_chat_phone_the_title_prompt_is_the_servers_own_sentence() -> None:
    k = kotlin_chat_phone()
    k.literal(k.chat_titles, ios("AssistantPersona.titleSystem"))


def test_chat_phone_the_prompt_keeps_every_kept_clause_word_for_word() -> None:
    k = kotlin_chat_phone()
    k.says(k.persona,
        "You are $NAME, a helpful voice assistant. Keep responses concise and ",
        "conversational — this is a voice interaction, so avoid markdown, bullet ",
        "lists, code blocks, and long structured responses. Speak naturally, in ",
        "short sentences. Most replies should be one to three sentences. You are ",
        "running on this phone with no internet. ",
        "You do have the phone's clock: when its reading is given, use it to answer ",
        "questions about the time, the date or the day and to work out other dates ",
        "and times from it, and don't mention it otherwise. ",
    )


def test_chat_phone_the_actions_and_facts_sentences_are_in_the_kotlin_and_not_in_ours() -> None:
    k = kotlin_chat_phone()
    k.says(k.persona,
        "The app itself, not you, handles a plainly worded request to set a timer",
        "You may also be given phone facts (what is playing",
    )
    lacks(k.persona, ios("AssistantStrings.cannotYet"))


def test_chat_phone_the_empty_chat_hint_keeps_every_clause_but_the_mic() -> None:
    k = kotlin_chat_phone()
    k.says(k.assistant_chat,
        "Type, or tap the mic and speak. Answers come from a model running on this phone, with no server and no ",
        "internet, and this chat stays on this phone.",
    )


def test_chat_phone_the_privacy_line_keeps_what_is_true_and_drops_what_is_not() -> None:
    k = kotlin_chat_phone()
    k.says(k.assistant_chat,
        "kept on this phone, in the app's private storage and outside backups.",
        "contacts or location.",
    )


def test_chat_phone_the_refusal_sentence_is_ours_alone_and_is_not_a_stopped() -> None:
    k = kotlin_chat_phone()
    lacks(k.controller, ios("AssistantStrings.refused"))


def test_chat_phone_the_stop_and_the_bubble_state() -> None:
    k = kotlin_chat_phone()
    k.literal(k.assistant_chat, ios("AssistantStrings.stop"))


def test_health_the_summary_and_no_detail_lines() -> None:
    k = kotlin_health()
    k.whole(
        ios("HealthPanelStrings.allFine"),
        ios("HealthPanelStrings.oneThing"),
        ios("HealthPanelStrings.oneThingAdmin"),
        ios("HealthPanelStrings.nothingNeedsAttention"),
        ios("HealthPanelStrings.adminSeesTheHouse"),
        ios("HealthPanelStrings.sharedScreenNote"),
        ios("HealthPanelStrings.adminSeesDetails"),
        ios("HealthPanelStrings.pairToSee"),
    )
    k.piece(ios("HealthPanelStrings.thingsSuffix"), ios("HealthPanelStrings.thingsAdminSuffix"))


def test_health_the_sections_and_their_counts() -> None:
    k = kotlin_health()
    k.whole(
        ios("HealthPanelStrings.needAttentionTitle"),
        ios("HealthPanelStrings.pausedTitle"),
        ios("HealthPanelStrings.pausedSub"),
        ios("HealthPanelStrings.pausesRiskyChanges"),
        ios("HealthPanelStrings.resolvedLabel"),
        ios("HealthPanelStrings.adminClearsThese"),
    )
    k.piece(ios("HealthPanelStrings.openSuffix"))


def test_health_the_admin_half_says_what_android_says() -> None:
    k = kotlin_health()
    k.whole(
        ios("HealthIncidentAdminWords.dashboardOrPhone"),
        ios("HealthIncidentAdminWords.detailsOrPhone"),
        ios("HealthIncidentAdminWords.live"),
        ios("HealthIncidentAdminWords.expected"),
        ios("HealthIncidentAdminWords.found"),
        ios("HealthIncidentAdminWords.acknowledge"),
        ios("HealthIncidentAdminWords.acknowledgeHint"),
        ios("HealthIncidentAdminWords.clear"),
        ios("HealthIncidentAdminWords.clearHint"),
        ios("HealthIncidentAdminWords.clearTitle"),
        ios("HealthIncidentAdminWords.clearBody"),
        ios("HealthIncidentAdminWords.noteLabel"),
        ios("HealthIncidentAdminWords.clearConfirm"),
        ios("HealthIncidentAdminWords.cancel"),
        ios("HealthIncidentAdminWords.acknowledged"),
    )


def test_health_the_dashboard_foot_and_its_button() -> None:
    k = kotlin_health()
    k.whole(
        ios("HealthPanelStrings.dashboardFoot"),
        ios("HealthPanelStrings.openTheDashboard"),
        ios("HealthPanelStrings.dashboardHash"),
        ios("HealthPanelStrings.noBrowser"),
    )


def test_health_the_fix_link_and_the_relative_time_separator() -> None:
    k = kotlin_health()
    k.piece(ios("HealthPanelStrings.openFixPrefix"), ios("HealthPanelStrings.atSeparator"))


def test_health_the_meta_lines_pieces() -> None:
    k = kotlin_health()
    k.whole(
        ios("HealthPanelStrings.tamperingWord"),
        ios("HealthPanelStrings.failureWord"),
        ios("HealthPanelStrings.acknowledgedWord"),
        ios("HealthPanelStrings.clearedWord"),
        ios("HealthPanelStrings.resolvedWord"),
        ios("HealthPanelStrings.metaSeparator"),
    )
    k.piece(ios("HealthPanelStrings.openedPrefix"))


def test_health_every_kinds_words() -> None:
    k = kotlin_health()
    k.whole(
        ios("HealthPanelStrings.kindMissing"),
        ios("HealthPanelStrings.kindStopped"),
        ios("HealthPanelStrings.kindRestarting"),
        ios("HealthPanelStrings.kindUnhealthy"),
        ios("HealthPanelStrings.kindOneshotFailed"),
        ios("HealthPanelStrings.kindDaemon"),
        ios("HealthPanelStrings.kindImage"),
        ios("HealthPanelStrings.kindUnknown"),
        ios("HealthPanelStrings.kindConfig"),
        ios("HealthPanelStrings.kindOutdated"),
        ios("HealthPanelStrings.kindNone"),
    )


def test_health_the_freeze_list() -> None:
    k = kotlin_health()
    k.whole(*ios("HealthFreezeList.lines"))


def test_health_the_derived_banners_sentences() -> None:
    k = kotlin_health()
    k.whole(ios("HealthPanelStrings.bannerOneContainer"), ios("HealthPanelStrings.bannerTamperTail"))
    k.piece(ios("HealthPanelStrings.bannerManySuffix"))


def test_health_the_admin_sentence_comes_from_the_shell_and_is_the_kotlins() -> None:
    k = kotlin_health()
    k.whole(ios("ShellStrings.adminAttention"))


def test_news_the_page_header_says_what_android_says() -> None:
    k = kotlin_news()
    k.says(
        ios("NewsStrings.title"),
        ios("NewsStrings.subtitle"),
        ios("NewsStrings.noPeople"),
        ios("NewsStrings.pickAPerson"),
        ios("NewsStrings.pickAPersonSub"),
        ios("NewsStrings.requestFailed"),
        ios("NewsStrings.unknownPerson"),
    )


def test_news_the_two_subtitles_are_not_the_same_sentence() -> None:
    k = kotlin_news()
    k.says(ios("NewsStrings.personSub"))


def test_news_the_poll_button_says_what_android_says() -> None:
    k = kotlin_news()
    k.says(ios("NewsStrings.pollNow"), ios("NewsStrings.polling"))


def test_news_the_heading_and_the_toast_are_the_kotlins_interpolations() -> None:
    k = kotlin_news()
    k.source_has("'s news", "polled — ", " new item")


def test_news_every_failure_verb_is_the_kotlins_verb() -> None:
    k = kotlin_news()
    k.says(
        ios("NewsStrings.verbPoll"),
        ios("NewsStrings.verbUpdateCategory"),
        ios("NewsStrings.verbAddTopic"),
        ios("NewsStrings.verbRemoveTopic"),
        ios("NewsStrings.verbAddFeed"),
        ios("NewsStrings.verbValidate"),
        ios("NewsStrings.verbRemoveFeed"),
        ios("NewsStrings.verbUpdateFavorite"),
    )


def test_news_the_briefing_card_says_what_android_says() -> None:
    k = kotlin_news()
    k.says(ios("NewsStrings.briefingLabel"), ios("NewsStrings.briefingSub"), ios("NewsStrings.noBriefing"))
    k.source_has("generated ")


def test_news_the_topic_card_says_what_android_says() -> None:
    k = kotlin_news()
    k.says(
        ios("NewsStrings.topicsLabel"),
        ios("NewsStrings.topicsSub"),
        ios("NewsStrings.freeformPlaceholder"),
        ios("NewsStrings.addTopic"),
        ios("NewsStrings.topicAdded"),
        ios("NewsStrings.noTopics"),
        ios("NewsStrings.topicKindFallback"),
        ios("NewsStrings.expand"),
        ios("NewsStrings.collapse"),
        ios("NewsStrings.removeTopic"),
        ios("NewsStrings.remove"),
    )


def test_news_the_remove_confirm_names_the_topic_in_ascii_quotes() -> None:
    k = kotlin_news()
    k.source_has("and its feeds?")


def test_news_the_feed_list_says_what_android_says() -> None:
    k = kotlin_news()
    k.says(
        ios("NewsStrings.loadingFeeds"),
        ios("NewsStrings.noFeedsFreeform"),
        ios("NewsStrings.noFeeds"),
        ios("NewsStrings.feedURLPlaceholder"),
        ios("NewsStrings.addFeed"),
        ios("NewsStrings.feedAdded"),
        ios("NewsStrings.feedFallbackTitle"),
        ios("NewsStrings.recheckValidity"),
        ios("NewsStrings.removeFeed"),
    )
    k.source_has(" feed${")


def test_news_the_saved_feed_says_what_android_says() -> None:
    k = kotlin_news()
    k.says(
        ios("NewsStrings.savedFeedLabel"),
        ios("NewsStrings.savedFeedSub"),
        ios("NewsStrings.noStories"),
        ios("NewsStrings.noStoriesSub"),
        ios("NewsStrings.untitledStory"),
        ios("NewsStrings.favorite"),
        ios("NewsStrings.unfavorite"),
    )


def test_news_the_heard_line_is_the_rails_own_wording() -> None:
    k = kotlin_news()
    k.source_has("heard ")


def test_news_the_ios_only_sentences_are_not_in_the_kotlin() -> None:
    k = kotlin_news()
    lacks(k.source,
        ios("NewsStrings.feedsUnread"),
        ios("NewsStrings.verbLoadFeeds"),
        ios("NewsStrings.freeformPlaceholderShort"),
    )


def test_alerts_the_titles_and_the_nouns_are_the_kotlins() -> None:
    k = kotlin_alerts()
    k.piece(
        ios("AlertsStrings.reminderTitlePrefix"),
        ios("AlertsStrings.timerTitlePrefix"),
        ios("AlertsStrings.secondsTimerSuffix"),
        ios("AlertsStrings.minutesTimerSuffix"),
    )
    k.whole(ios("AlertsStrings.noRoom"), ios("AlertsStrings.timerNoun"), ios("AlertsStrings.reminderNoun"))


def test_alerts_the_help_words_are_the_kotlins() -> None:
    k = kotlin_alerts()
    k.whole(ios("AlertsStrings.helpUntitled"), ios("AlertsStrings.helpBody"))


def test_alerts_the_incident_words_are_the_kotlins() -> None:
    k = kotlin_alerts()
    k.whole(
        ios("AlertsStrings.incidentTamperTitle"),
        ios("AlertsStrings.incidentOutdatedTitle"),
        ios("AlertsStrings.incidentFailedTitle"),
        ios("AlertsStrings.incidentSharedTitle"),
        ios("AlertsStrings.incidentBodySeparator"),
    )


def test_alerts_the_rows_three_words_are_the_kotlins() -> None:
    k = kotlin_alerts()
    k.whole(ios("AlertsStrings.notificationsOff"), ios("AlertsStrings.turnOn"), ios("AlertsStrings.notNow"))


def test_alerts_the_ios_only_sentences_are_not_in_the_kotlin() -> None:
    k = kotlin_alerts()
    lacks(k.haystack,
        ios("AlertsStrings.askTitle"),
        ios("AlertsStrings.askBody"),
        ios("AlertsStrings.askConfirm"),
        ios("AlertsStrings.openSettings"),
    )


def test_alerts_the_strings_this_port_leaves_out_are_real_kotlin_strings() -> None:
    k = kotlin_alerts()
    has(k.haystack,
        "Timers may ring a few minutes late on this phone",
        "couldn't reach Domovoi to confirm",
        "going off now",
        "Domovoi sent you something in Chat",
    )


def test_ai_settings_the_chat_panel_says_what_the_kotlin_says() -> None:
    k = kotlin_ai_settings()
    k.whole(k.chat_panel,
        ios("AiSettingsStrings.headsUpTitle"),
        ios("AiSettingsStrings.headsUpSub"),
        ios("AiSettingsStrings.switchOn"),
        ios("AiSettingsStrings.switchOff"),
        ios("AiSettingsStrings.offNote"),
        ios("AiSettingsStrings.notWarnedHeading"),
        ios("AiSettingsStrings.warnAgain"),
        ios("AiSettingsStrings.manualLink"),
    )


def test_ai_settings_the_signpost_says_what_the_kotlin_says() -> None:
    k = kotlin_ai_settings()
    k.whole(k.settings_screen,
        ios("AiSettingsStrings.dashboardTitle"),
        ios("AiSettingsStrings.dashboardSub"),
        ios("AiSettingsStrings.openOnTheDashboard"),
        ios("AiSettingsStrings.noServer"),
    )
