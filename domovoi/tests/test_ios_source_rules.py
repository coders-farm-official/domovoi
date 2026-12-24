"""Rules the iPhone app's source is held to, read as text.

The app target is compiled by nothing in the package, so these were Swift
tests that only read ``.swift`` files. They run here, on Ubuntu, in the
ordinary test job whenever a source file changes. What a screen actually does
is the Simulator's UI tests to say; these stop a known shape coming back.

DB-free.
"""

from __future__ import annotations

import re

from domovoi.tests.apple_source import (
    arguments,
    before_comment,
    between,
    code,
    innermost_gate,
    occurrences,
    read,
    squeezed,
    swift_files,
    without_comment_lines,
)

APP = "ios/Domovoi"
KIT = "ios/Packages/DomovoiKit/Sources/DomovoiKit"


def _app_and_package_sources() -> dict[str, str]:
    """Every ``.swift`` file of the app's own code (not tests, not build
    output)."""
    out = {}
    for rel in swift_files("ios"):
        parts = rel.split("/")
        if not any(p.startswith(".dd") or p == ".build" or p.endswith("Tests") for p in parts):
            out[rel] = read(rel)
    assert f"{KIT}/AwayChatClient.swift" in out, "the scan found the sources"
    return out


# --- away chat --------------------------------------------------------------


def test_no_source_file_mentions_quantum() -> None:
    files = swift_files("ios/Packages/DomovoiKit/Sources") + swift_files(APP)
    assert files
    for rel in files:
        assert "quantum" not in read(rel).lower(), rel


def test_the_chat_header_label_is_gone() -> None:
    text = read(f"{APP}/Chat/AwayChatView.swift")
    assert "hybridLink" not in text
    assert "futureProof" not in text
    assert "future-proof" not in text.lower()


def test_no_key_material_is_public_api() -> None:
    hybrid = read(f"{KIT}/AwayHybrid.swift")
    assert not [ln for ln in hybrid.split("\n") if ln.strip().startswith("public ")], (
        "AwayHybrid.swift has no public declaration"
    )
    # Noise's public surface adds only flags and counters, no bytes.
    for line in read(f"{KIT}/AwayNoise.swift").split("\n"):
        if any(word in line for word in ("hybridTransport", "rekey", "chainingKey")):
            assert not line.strip().startswith("public "), line


def _uses(needle: str, text: str) -> list[tuple[str, bool]]:
    """The code lines holding ``needle``, with whether each sits inside an
    active ``#if DEBUG`` (a stack, so other ``#if``s nest; ``#else`` of a
    DEBUG block is not DEBUG)."""
    stack: list[bool] = []
    found = []
    for raw in text.split("\n"):
        line = raw.strip()
        if line.startswith("#if"):
            stack.append(line == "#if DEBUG")
        elif line.startswith(("#else", "#elseif")):
            if stack:
                stack[-1] = False
        elif line.startswith("#endif"):
            if stack:
                stack.pop()
        elif needle in line and not line.startswith("//"):
            found.append((line, any(stack)))
    return found


def _debug_only_files(needle: str) -> list[str]:
    files = []
    for path, text in _app_and_package_sources().items():
        hits = _uses(needle, text)
        if hits:
            files.append(path.rsplit("/", 1)[-1])
        for line, debug in hits:
            assert debug, f"outside #if DEBUG: {line}"
    return files


def test_classic_only_switch_is_debug_only_and_only_in_the_session() -> None:
    """``AwayPrefaceTestPolicy.classicOnly``: release compiles it out, and
    nothing outside tests can set it."""
    assert _debug_only_files("AwayPrefaceTestPolicy") == ["AwayChatClient.swift"]


def test_classic_only_is_never_set_in_the_app_sources() -> None:
    write = re.compile(r"classicOnly\s*=(?!=)")
    for path, text in _app_and_package_sources().items():
        for line, _ in _uses("classicOnly", text):
            if write.search(line):
                # the enum's backing store and setter
                assert "_classicOnly" in line and path.endswith("AwayChatClient.swift"), f"{path}: {line}"
        # Nothing outside the enum's own file even names the storage.
        if not path.endswith("AwayChatClient.swift"):
            assert not _uses("classicOnly", text), path


def test_no_pq_env_hook_is_read_only_in_away_hybrid_inside_debug() -> None:
    assert _debug_only_files("DOMOVOI_TEST_NO_PQ") == ["AwayHybrid.swift"]


def test_the_env_hook_is_gated_by_the_test_bundle_check() -> None:
    text = read(f"{KIT}/AwayHybrid.swift")
    assert "testNoPqHookActive(environment:" in text
    assert 'NSClassFromString("XCTestCase") != nil' in text
    assert 'environment["DOMOVOI_TEST_NO_PQ"] == "1" { return false }' not in text, "no ungated read"


# --- friend houses ----------------------------------------------------------

FH = f"{APP}/FriendHouses"


def test_the_household_screens_never_touch_the_close_routes() -> None:
    for name in ("ScreenView", "ConversationView", "ListsViews", "SharesViews"):
        text = read(f"{FH}/FriendHouses{name}.swift")
        assert text
        for gone in ("setClose", "dismissCloseNote", "FhCloseWords", "closeNote", "startCheck"):
            assert gone not in text, f"{name}: {gone}"


def test_the_admin_tab_does_the_designs_jobs_only() -> None:
    """No friend files, renaming, verifying, this house's name or apps."""
    for rel in (f"{FH}/FriendHousesAdminZone.swift", f"{KIT}/FriendHousesAdmin.swift"):
        text = without_comment_lines(read(rel))
        assert "FriendHousesAdmin" in text, f"{rel} was read"
        for gone in ("invites", "preview", "/verified", "PATCH", "settings", "/apps", "proof"):
            assert gone not in text, f"{rel}: {gone}"
    view = without_comment_lines(read(f"{FH}/FriendHousesAdminZone.swift"))
    for there in ("FhAdminWords.saveCopy", "FhAdminWords.delete", "FhAdminWords.saveFirst", "conversationFile",
                  "deleteConversation"):
        assert there in view, there


def test_the_household_screens_never_save_or_delete() -> None:
    files = [f"{FH}/FriendHouses{n}.swift" for n in ("ScreenView", "ConversationView", "ListsViews", "PlainText")]
    files += [f"{KIT}/FriendHousesApi.swift", f"{KIT}/FriendHousesModels.swift"]
    for rel in files:
        text = without_comment_lines(read(rel))
        assert text, f"{rel} was read"
        for gone in ("Save a copy", '"Delete"', "saveCopy", "saveFirst", "conversationFile", "deleteConversation",
                     "/export"):
            assert gone not in text, f"{rel}: {gone}"


# Text from another house is plain text on this phone.

FH_BANNED = (
    "AttributedString", "NSAttributedString", "markdown", "Markdown", "LocalizedStringKey", "NSDataDetector",
    "dataDetector", "Link(", "openURL", "UIApplication.shared.open", "AsyncImage", "WKWebView",
    "SFSafariViewController", "UITextView", "LPLinkView", "LPMetadataProvider", "textSelection(.enabled)",
    "print(", "NSLog", "os_log", "Logger(", "debugPrint(", "dump(",
)


def _folder(folder: str, prefix: str = "") -> dict[str, str]:
    """Each Swift file directly in ``folder`` as name to code, comment lines
    dropped: a comment may name what is avoided and the code may not use it."""
    out = {}
    for rel in swift_files(folder):
        name = rel.removeprefix(folder + "/")
        if "/" not in name and name.startswith(prefix):
            out[name] = without_comment_lines(read(rel))
    return out


def _fh_app() -> dict[str, str]:
    return _folder(FH)


def _fh_kit() -> dict[str, str]:
    return _folder(KIT, "FriendHouse")


def test_the_friend_houses_files_are_there() -> None:
    assert len(_fh_app()) == 6, sorted(_fh_app())
    assert len(_fh_kit()) == 7, sorted(_fh_kit())


def test_every_friend_houses_text_is_verbatim() -> None:
    texts = 0
    for name, text in _fh_app().items():
        texts += len(re.findall(r"\bText\(verbatim:", text))
        assert not re.search(r"\bText\((?!verbatim:)", text), f"{name} has a Text that is not verbatim"
    assert texts > 5, "the scan found no Text at all: it is not reading the files"


def test_no_friend_houses_control_takes_a_string_literal() -> None:
    controls = (r"\b(Button|Label|TextField|SecureField|Toggle|Menu|accessibilityLabel|accessibilityValue|"
                r'accessibilityHint|navigationTitle|alert|confirmationDialog)\(\s*"')
    for name, text in _fh_app().items():
        found = [m.group(1) for m in re.finditer(controls, text)]
        assert not found, f"{name} hands a string literal to {found}: that is a LocalizedStringKey"


def test_the_plain_text_view_keeps_every_line() -> None:
    plain = _fh_app()["FriendHousesPlainText.swift"]
    assert "Text(verbatim: text)" in plain
    assert ".lineLimit(nil)" in plain
    assert ".fixedSize(horizontal: false, vertical: true)" in plain


def test_nothing_turns_friend_text_into_links_markup_fetches_or_logs() -> None:
    for name, text in [*_fh_app().items(), *_fh_kit().items()]:
        for word in FH_BANNED:
            assert word not in text, f"{name} uses {word}"


def test_the_friend_houses_log_lines_carry_no_text() -> None:
    calls = 0
    for name, text in _fh_kit().items():
        for line in text.split("\n"):
            if 'log("' not in line:
                continue
            calls += 1
            for bad in (".body", ".name", ".title", ".text", "lastError", "detail", "\\(error)", ".message"):
                assert bad not in line, f'{name}: "{line.strip()}" may log {bad}'
    assert calls > 0, "the scan found no log line: it is not reading the files"


# --- the shell's look -------------------------------------------------------


def test_the_hint_setter_writes_through_the_whole_hint_rule() -> None:
    raw = read(f"{APP}/Shell/ShellHintInkAppearance.swift")
    text = "\n".join(ln for ln in raw.split("\n") if not ln.strip().startswith("//"))
    assert "func shellHintInkSetAttributedPlaceholder" in text
    assert "HintInk.inkingTheWholeHint(text, key: .foregroundColor, ink: HintInk.ink)" in text
    assert "enumerateAttribute(" not in text, "the setter walks the hint's runs again"


# A filled button's label colour is its style's, never a site's.

FILL_STYLES = ("BrandFillButtonStyle()", "DangerFillButtonStyle()")


def _app_code() -> dict[str, str]:
    return {rel: code(read(rel)) for rel in swift_files(APP)}


def _lines(needle: str, text: str) -> list[int]:
    return [text.count("\n", 0, m.start()) + 1 for m in re.finditer(re.escape(needle), text)]


def test_the_filled_button_walk_reads_the_app() -> None:
    sources = _app_code()
    assert len(sources) > 100, f"read {len(sources)} Swift files under {APP}"
    brand = sum(text.count("BrandFillButtonStyle()") for text in sources.values())
    danger = sum(text.count("DangerFillButtonStyle()") for text in sources.values())
    assert brand >= 20, "a filled button went back to something else, or the comment stripper is eating code"
    assert danger >= 2


def test_no_button_is_filled_by_a_system_prominent_style() -> None:
    """A system prominent style draws its label white unless the site names a
    colour (2.05:1 on the amber), and grey on grey while disabled."""
    offenders = [
        f"{path}:{line} {spelling}"
        for path, text in _app_code().items()
        for spelling in (".borderedProminent", "BorderedProminentButtonStyle", ".glassProminent",
                         "GlassProminentButtonStyle")
        for line in _lines(spelling, text)
    ]
    assert not offenders, "use BrandFillButtonStyle() or DangerFillButtonStyle()"


def test_the_fill_styles_pass_their_measured_pairs() -> None:
    styles = _app_code()[f"{APP}/Shell/InkButtonStyles.swift"]
    for pair in ("FillButtonLabel(configuration: configuration, fill: .brand, text: .brandFg)",
                 "FillButtonLabel(configuration: configuration, fill: .danger, text: .dangerFg)"):
        assert styles.count(pair) == 1, pair
    for drawn in (".foregroundStyle(isEnabled ? text : Color.fgMuted)", ".fill(isEnabled ? fill : Color.clear)"):
        assert styles.count(drawn) == 1, drawn


def test_no_fill_styled_label_names_its_own_colour() -> None:
    """A colour on the label's own view beats the style's: nothing between the
    nearest ``Button`` and its fill style may name one."""
    offenders, sites = [], 0
    button = re.compile(r"(?<![\w])Button(?=\s*[({])")
    for path, text in _app_code().items():
        for style in FILL_STYLES:
            for found in re.finditer(re.escape(f".buttonStyle({style})"), text):
                sites += 1
                line = text.count("\n", 0, found.start()) + 1
                starts = [m.start() for m in button.finditer(text, 0, found.start())]
                if not starts:
                    offenders.append(f"{path}:{line} no `Button` before {style}")
                    continue
                span = text[starts[-1] : found.start()]
                offenders += [
                    f"{path}:{line} {colour} inside a {style} label"
                    for colour in (".foregroundStyle(", ".foregroundColor(")
                    if colour in span
                ]
    assert sites > 0, "no fill-styled button was found to read"
    assert not offenders


# The shell's three view bodies ask ``ShellHeaderFold``.


def _shell(name: str) -> str:
    return code(read(f"{APP}/Shell/{name}.swift"))


def _bodies() -> dict[str, str]:
    return {name: _shell(name) for name in ("WorkspaceView", "ShellChromeViews", "LocalShellView")}


def test_the_three_view_bodies_are_where_this_looks_for_them() -> None:
    bodies = _bodies()
    assert all(bodies.values())
    assert "struct WorkspaceView" in bodies["WorkspaceView"]
    assert "struct ShellScrollAwayChrome" in bodies["ShellChromeViews"]
    assert "struct LocalShellView" in bodies["LocalShellView"]


def test_both_shells_draw_the_bar_only_behind_the_rule() -> None:
    for name in ("WorkspaceView", "LocalShellView"):
        text = _shell(name)
        assert text.count("ShellTopBar(") == 1, f"{name}: a second bar is one this does not cover"
        gate = innermost_gate("ShellTopBar(", text)
        assert gate and "drawsBarAboveTheStack" in gate, f"{name}: the gate on ShellTopBar is {gate!r}"


def test_no_view_body_hard_codes_a_fold_case() -> None:
    for name, text in _bodies().items():
        for case in ("barAboveTheStack", "titleInsideTheStack", "noHeaderAtAll"):
            assert f".{case}" not in text, f"{name} names the fold case .{case}"
        for use in occurrences("ShellHeaderFold.", text):
            assert use.startswith("ShellHeaderFold.forHeader("), f"{name} uses ShellHeaderFold as {use!r}"


def test_the_scroll_away_title_comes_from_the_computed_fold() -> None:
    chrome = _shell("ShellChromeViews")
    assert "fold.navigationTitle(crumb:" in chrome
    assert chrome.count("navigationTitle(crumb:") == 1
    assert "navigationTitle(Text(verbatim: title" in chrome
    assert chrome.count("navigationTitle(") == 2, "`content` in two arms rebuilds every screen"


def test_the_toolbar_pill_hangs_only_where_the_fold_gave_a_title() -> None:
    chrome = _shell("ShellChromeViews")
    gate = innermost_gate("ShellPillToolbarButton(", chrome)
    assert gate and "let pill" in gate and "title != nil" in gate, gate
    pill = chrome.find("ShellPillToolbarButton(pill:")
    badge = chrome.find("AdminBadgeButton(badge: admin")
    assert 0 <= pill < badge, "the admin badge comes after the pill"
    assert innermost_gate("AdminBadgeButton(badge: admin", chrome) == "if let admin"
    assert chrome.count(".toolbar {") == 1


def test_the_fold_is_always_asked_with_the_environments_type_size() -> None:
    asked = 0
    for name, text in _bodies().items():
        for call in arguments("ShellHeaderFold.forHeader(", text):
            asked += 1
            assert ("isAccessibilitySize: typeSize.isAccessibilitySize" in call
                    or "isAccessibilitySize: dynamicTypeSize.isAccessibilitySize" in call), f"{name}: {call}"
    assert asked == 3


def test_the_headerless_variant_is_wired_from_the_audit_strip() -> None:
    assert _shell("WorkspaceView").count("drawn: AuditStrip.active != .topBar") == 3
    assert "drawn: true" in _shell("LocalShellView")


def test_the_local_shell_wraps_a_tab_only_when_the_header_goes_inside() -> None:
    gate = innermost_gate("NavigationStack", _shell("LocalShellView"))
    assert gate and "putsTheHeaderInsideTheStack" in gate, gate


def test_the_chrome_body_asks_the_rule_for_the_toolbar_role() -> None:
    chrome = _shell("ShellChromeViews")
    assert "struct ShellScrollAwayChrome" in chrome
    assert len(occurrences("toolbarRole(", chrome)) == 1
    applied = arguments("toolbarRole(", chrome)[0]
    assert ("ShellBackButtonWord.isDrawn( isAccessibilitySize: typeSize.isAccessibilitySize )" in applied
            or "ShellBackButtonWord.isDrawn(isAccessibilitySize: typeSize.isAccessibilitySize)" in applied), applied
    assert ".automatic" in applied and ".editor" in applied


# --- the manual -------------------------------------------------------------

MANUAL = f"{APP}/Manual"
MANUAL_FILES = ("ManualView", "ManualMapView", "ManualPageView", "ManualLiveView", "ManualBackSwipe")


def _manual(name: str) -> str:
    return code(read(f"{MANUAL}/{name}.swift"))


def test_the_manual_files_are_where_this_looks_for_them() -> None:
    for name in MANUAL_FILES:
        assert _manual(name), name
    screen = _manual("ManualView")
    assert "struct ManualView" in screen
    assert "ManualBackSwipe(" in screen


def test_every_manual_level_is_drawn_inside_the_view_that_installs_the_links() -> None:
    parts = _manual("ManualView").split("struct ManualView:")
    assert len(parts) == 2, "`struct ManualView:` is written once"
    span = parts[-1].split("\nstruct ", 1)[0]
    assert ".environment(\\.openURL, links)" in span
    assert "ManualLevelView(doc: doc, manual: manual, scrolls: false)" in span
    assert "ManualLevelView(doc: doc, manual: manual, scrolls: true)" in span


def test_no_manual_level_is_presented_outside_its_environment() -> None:
    for name in MANUAL_FILES:
        assert "navigationDestination" not in _manual(name), name


def test_the_manual_writes_nothing_on_its_way_out() -> None:
    screen = _manual("ManualView")
    assert "onDisappear" not in screen
    assert "stop()" not in screen
    assert "@State private var hold: ManualScreenHold?" in screen
    assert "ManualScreenHold(manual)" in screen


def test_the_manual_swipe_is_only_taken_while_the_manual_is_on_top() -> None:
    assert "manualIsOnTop: model.navigation.route == .manual" in _manual("ManualView")
    swipe = _manual("ManualBackSwipe")
    assert "guard decide() == .upALevel else { return false }" in swipe
    assert "interactivePopGestureRecognizer?.require(toFail: edge)" in swipe


def _span(declaration: str, name: str) -> str | None:
    """One top-level declaration's own source, squeezed; None unless it is
    written exactly once, so a reading over nothing cannot pass."""
    lines = _manual(name).split("\n")
    if sum(line.startswith(declaration) for line in lines) != 1:
        return None
    start = next(i for i, line in enumerate(lines) if line.startswith(declaration))
    out = [lines[start]]
    for line in lines[start + 1 :]:
        if line and not line[0].isspace() and line[0] != "}":
            break
        out.append(line)
    return squeezed("\n".join(out))


def test_every_file_and_type_the_motion_readings_use_is_there() -> None:
    for declaration, name in (
        ("struct ManualMapStage:", "ManualMapView"),
        ("extension Animation", "ManualMapView"),
        ("struct ManualCameraEffect:", "ManualMapView"),
        ("struct ManualMapWires:", "ManualMapView"),
        ("struct ManualView:", "ManualView"),
        ("struct ManualLevelView:", "ManualView"),
        ("struct ManualMapPage:", "ManualPageView"),
        ("struct ManualThingsRow:", "ManualLiveView"),
    ):
        assert _span(declaration, name) is not None, f"`{declaration}` is not written exactly once in {name}"


def test_the_stage_glides_on_the_focus_and_cuts_under_reduce_motion() -> None:
    stage = _span("struct ManualMapStage:", "ManualMapView") or ""
    glide = ".animation(reduceMotion?nil:.manualGlide,value:focus?.id)"
    assert stage.count(glide) == 1
    # the last modifier of `body`: on anything narrower the rest of the stage cuts
    assert stage.count(glide + "}privatevarshownIDs") == 1


def test_reduce_motion_is_handed_from_the_environment_to_the_stage() -> None:
    level = _span("struct ManualLevelView:", "ManualView") or ""
    assert level.count("@Environment(\\.accessibilityReduceMotion)privatevarreduceMotion") == 1
    assert level.count("ManualMapPage(doc:doc,manual:manual,focus:doc.topic(place.topicID),"
                       "reduceMotion:reduceMotion,scrolls:scrolls)") == 1
    assert level.count("reduceMotion") == 3, "declaration and one hand-off"
    page = _span("struct ManualMapPage:", "ManualPageView") or ""
    assert page.count("letreduceMotion:Bool") == 1
    assert page.count("ManualMapStage(doc:doc,manual:manual,focus:focus,reduceMotion:reduceMotion)") == 1
    assert page.count("reduceMotion") == 3, "property and one hand-off"
    stage = _span("struct ManualMapStage:", "ManualMapView") or ""
    assert stage.count("letreduceMotion:Bool") == 1
    assert stage.count("reduceMotion=") == 0, "shadowed with a local"


def test_the_glide_and_the_fade_are_built_from_androids_numbers() -> None:
    animation = _span("extension Animation", "ManualMapView") or ""
    assert ("staticvarmanualGlide:Animation{.timingCurve(ManualGlide.curve.x1,ManualGlide.curve.y1,"
            "ManualGlide.curve.x2,ManualGlide.curve.y2,duration:ManualGlide.duration)}") in animation
    assert ("staticvarmanualFade:Animation{.timingCurve(ManualGlide.fadeCurve.x1,ManualGlide.fadeCurve.y1,"
            "ManualGlide.fadeCurve.x2,ManualGlide.fadeCurve.y2,duration:ManualGlide.fade)}") in animation


def test_a_manual_node_fades_and_cuts_under_reduce_motion() -> None:
    stage = _span("struct ManualMapStage:", "ManualMapView") or ""
    assert stage.count(".transition(reduceMotion?AnyTransition.identity:"
                       "AnyTransition.opacity.animation(.manualFade))") == 1


def test_the_manual_camera_moves_as_three_numbers() -> None:
    stage = _span("struct ManualMapStage:", "ManualMapView") or ""
    assert ".modifier(ManualCameraEffect(camera:camera))" in stage
    assert "ManualMapWires(camera:camera," in stage
    pair = "AnimatablePair(camera.k,AnimatablePair(camera.x,camera.y))"
    effect = _span("struct ManualCameraEffect:", "ManualMapView") or ""
    assert effect.startswith("structManualCameraEffect:GeometryEffect{")
    assert pair in effect
    assert all(p in effect for p in ("a:CGFloat(camera.k)", "d:CGFloat(camera.k)", "camera.translation(width:"))
    wires = _span("struct ManualMapWires:", "ManualMapView") or ""
    assert wires.startswith("structManualMapWires:View,Animatable{")
    assert pair in wires
    # SwiftUI animates by setting: a no-op setter drops every frame.
    setter = "set{camera=ManualCamera(k:newValue.first,x:newValue.second.first,y:newValue.second.second)}"
    assert effect.count(setter) == 1
    assert wires.count(setter) == 1


def test_the_map_and_every_cluster_share_one_stage() -> None:
    level = _span("struct ManualLevelView:", "ManualView") or ""
    assert level.count("ManualMapPage(") == 1
    assert "focus:doc.topic(place.topicID)" in level
    page = _span("struct ManualMapPage:", "ManualPageView") or ""
    assert page.count("ManualMapStage(") == 1
    assert sum(squeezed(_manual(name)).count("ManualMapStage(") for name in MANUAL_FILES) == 1
    assert ".id(" not in level
    assert ".id(" not in page


def test_voiceovers_escape_is_the_swipes_decision() -> None:
    view = _span("struct ManualView:", "ManualView") or ""
    assert ".accessibilityElement(children:.contain).accessibilityAction(.escape){escape()}" in view
    assert ("privatefuncescape(){switchback(manual){case.upALevel:manual?.up()"
            "case.leaveTheManual:dismiss()case.notTheManuals:break}}") in view


def test_the_network_badge_is_grey() -> None:
    row = _span("struct ManualThingsRow:", "ManualLiveView") or ""
    assert "ManualPill(label:words,tone:.idle)" in row
    assert "tone:.warn" not in squeezed(_manual("ManualLiveView"))


# --- rooms ------------------------------------------------------------------


def test_the_room_screen_writes_nothing_on_its_way_out() -> None:
    """``onDisappear`` cannot tell a cover from a pop."""
    screen = code(read(f"{APP}/Rooms/RoomsDetailView.swift"))
    assert "struct RoomsRoomScreen" in screen
    assert ".onDisappear" not in screen
    assert "release()" not in screen
    assert "close()" not in screen
    assert "@State private var hold: RoomsScreenHold?" in screen
    assert "RoomsScreenHold(model, roomID: open.roomID" in screen


# --- room mode --------------------------------------------------------------

ROOM_MODE = f"{KIT}/RoomMode"

# What iOS 15 does not have (ROOMMODE-MAP §6.0): the package's platforms say
# iOS 18, so the compiler will not catch these.
NEWER_THAN_IOS15 = (
    (r"\bimport\s+Synchronization\b", "Synchronization is iOS 18: use RoomLock"),
    (r"\bMutex\b", "Mutex is iOS 18: use RoomLock"),
    (r"\bAtomic\s*<", "Synchronization's Atomic is iOS 18"),
    (r"\bimport\s+Observation\b", "Observation is iOS 17, and room-mode logic stays plain"),
    (r"@Observable\b", "Observation is iOS 17, and room-mode logic stays plain"),
    (r"\bDuration\b", "Duration is iOS 16: use nanoseconds or TimeInterval"),
    (r"Task\.sleep\s*\(\s*for:", "Task.sleep(for:) is iOS 16: use nanoseconds:"),
    (r"Task\.sleep\s*\(\s*until:", "Task.sleep(until:) is iOS 16"),
    (r"\b(ContinuousClock|SuspendingClock)\b", "Clock is iOS 16"),
    (r"\bclock\s*:\s*\.(continuous|suspending)\b", "Clock is iOS 16"),
    (r"\.appending\s*\(\s*(path|component|components)\s*:", "URL.appending(path:) is iOS 16"),
    (r"\bRegex\s*[<(]", "Regex is iOS 16"),
    (r"(^|[\s(=])#/", "regex literals are iOS 16"),
    (r"\bthrows\s*\(", "typed throws need the Swift 6 runtime on iOS 18"),
    (r"\bNSLock\(\)\.withLock\b", "NSLock.withLock is iOS 16: use RoomLock"),
    (r"\bimport\s+(SwiftUI|UIKit)\b", "room-mode logic imports no UI framework"),
    (r"\bShellModel\b|\bAppContainer\b|\bPlayerModel\b", "room-mode logic never reaches the household app's models"),
)


def test_room_mode_sources_use_nothing_newer_than_ios15() -> None:
    files = [f for f in swift_files(ROOM_MODE) if f.count("/") == ROOM_MODE.count("/") + 1]
    assert f"{ROOM_MODE}/RoomModeContracts.swift" in files, "the scan is not looking at the room-mode folder"
    found = [
        f"{rel}:{number}: {why}: {raw.strip()}"
        for rel in files
        for number, raw in enumerate(read(rel).split("\n"), 1)
        for pattern, why in NEWER_THAN_IOS15
        if re.search(pattern, before_comment(raw))
    ]
    assert not found, "room-mode code must stay iOS-15-clean"


def test_the_ios15_guard_catches_what_it_names() -> None:
    def caught(line: str) -> bool:
        return any(re.search(pattern, line) for pattern, _ in NEWER_THAN_IOS15)

    for example in (
        "import Synchronization", "let m = Mutex(0)", "import Observation", "@Observable final class A {}",
        "let d: Duration = .seconds(1)", "try await Task.sleep(for: .seconds(1))", "let c = ContinuousClock()",
        'url.appending(path: "x")', 'let r = try Regex("a")', "let r = #/a+/#", "func f() throws(MyError) {}",
        "NSLock().withLock { }", "import SwiftUI", "let s: ShellModel",
    ):
        assert caught(example), f"not caught: {example}"
    assert before_comment("    /// Mutex is iOS 18") == ""
    assert before_comment("let a = 1 // Mutex") == "let a = 1 "
    for line in ("func f() throws -> Int", "try await Task.sleep(nanoseconds: 1)", "lock.withLock { $0 }"):
        assert not caught(line), f"wrongly caught: {line}"


def _engine_sources() -> dict[str, str]:
    out = {rel.rsplit("/", 1)[-1]: read(rel) for rel in swift_files(ROOM_MODE) if "/RoomEngine" in rel}
    assert "RoomEngine.swift" in out
    assert "RoomEngineListen.swift" in out
    return out


def test_the_engine_reads_the_microphone_only_through_the_mute_aware_room_mic() -> None:
    sources = _engine_sources()
    assert "RoomMic(" in sources["RoomEngineListen.swift"], "the listening thread builds its RoomMic"
    for name, text in sources.items():
        for line in text.split("\n"):
            assert ".start(call:" not in before_comment(line), f"{name} opens a source itself: {line}"
            assert ".read(into:" not in before_comment(line), f"{name} reads a source itself: {line}"


def test_a_drop_in_checks_the_rule_first() -> None:
    connect = _engine_sources()["RoomEngineConnect.swift"]
    assert "func onDropinStart(" in connect
    body = connect.split("func onDropinStart(", 1)[1][:800]
    assert "Self.acceptsDropin(" in body


def test_room_mode_never_says_satellite() -> None:
    """Protocol names (``satellite_id``) are words, not sentences."""
    files = [
        rel
        for folder in (ROOM_MODE, f"{APP}/RoomMode")
        for rel in swift_files(folder)
        if rel.count("/") == folder.count("/") + 1
    ]
    said = []
    for rel in files:
        for raw in read(rel).split("\n"):
            line = raw.strip()
            if line.startswith(("//", "*", "/*")):
                continue
            for inner in re.findall(r'"((?:[^"\\]|\\.)*)"', line.split(" // ", 1)[0]):
                words = re.sub(r"\\\([^)]*\)", "", inner)  # an interpolation's code is not words
                if " " in words and "satellite" in words.lower():
                    said.append(f"{rel}: {words}")
    assert len(files) > 20, "the scan is not reading room mode's sources"
    assert not said


def test_the_entry_card_says_preview_beside_the_choice() -> None:
    src = read(f"{APP}/RoomMode/RoomModeEntryCard.swift")
    card = between(src, "struct RoomModeEntryCard", "struct RoomModeEntryLine")
    assert "RoomPreviewLabel()" in card
    assert "RoomModeStrings.entryTitle" in card and "RoomModeStrings.entryButton" in card
    assert "struct RoomModeEntryLine" in src
    assert "RoomModeStrings.previewLabel" in src.split("struct RoomModeEntryLine")[1], (
        "the no-server line says preview too"
    )


def test_the_room_explainer_says_preview_too() -> None:
    src = read(f"{APP}/RoomMode/RoomSetupView.swift")
    explainer = between(src, "struct RoomExplainerView", "RoomModeStrings.startRoomMode")
    assert "RoomPreviewLabel()" in explainer


def test_the_room_media_card_is_plain_text_and_no_caption() -> None:
    views = read(f"{APP}/RoomMode/RoomDisplayViews.swift")
    card = between(views, "struct RoomMediaCard", "struct RoomTimersCard")
    assert "tile.caption" not in card and "Might show" not in card, "no caption on a room's screen"
    assert "Text(verbatim: media.said)" in card
    assert "AttributedString" not in card and "markdown" not in card and "Link(" not in card
