"""The phonemizer's behaviour beyond the golden fixture: the shipped
pronunciations, the "say it like" format, the data files, and that no
input makes it raise (it sits in front of every spoken reply)."""

from __future__ import annotations

import hashlib
import threading
from pathlib import Path

import pytest

from domovoi.phonemizer import (
    DATA_DIR,
    Phonemizer,
    default_id_map,
    dialect_for_espeak_voice,
    fit_to_map,
    speaks_anything,
    PronunciationError,
    format_pronunciation_text,
    get_phonemizer,
    parse_pronunciation_text,
    parse_say_it_like,
    phoneme_ids,
    pronunciation_key,
    respell_arpa,
    unknown_symbols,
)


@pytest.fixture(scope="module")
def ph() -> Phonemizer:
    return get_phonemizer()


# ── the shipped list ──────────────────────────────────────────────────────


def test_domovoi_is_doh_moe_voy(ph):
    """The owner's pronunciation (2026-10-12): DOH-moe-voy, stress on the
    first syllable, a full "oh" in the middle (not DOM-uh-voy)."""
    assert ph.phonemize("Domovoi") == ["dˈəʊməʊvˌɔɪ"]
    assert ph.phonemize("Hey Domovoi!") == ["hˈeɪ dˈəʊməʊvˌɔɪ!"]
    assert ph.phonemize("Domovoi's timer.") == ["dˈəʊməʊvˌɔɪz tˈaɪmə."]
    assert ph.pronunciations()["domovoi"].phones == ("D", "OW1", "M", "OW2", "V", "OY2")


def test_domo_is_doh_moe(ph):
    assert ph.phonemize("Hey Domo.") == ["hˈeɪ dˈəʊməʊ."]


def test_nguyen_is_win(ph):
    assert ph.phonemize("Nguyen") == ["wˈɪn"]


def test_without_the_list_the_dictionary_and_model_decide():
    bare = Phonemizer(pronunciations=[])
    assert bare.phonemize("Nguyen") == ["nuːjˈɛn"]
    assert bare.phonemize("Domovoi") != ["dˈəʊməʊvˌɔɪ"]


# ── the "say it like" format ──────────────────────────────────────────────


def test_capitals_mark_the_stress(ph):
    first = ph.resolve_pronunciation("Siobhan", "SHIV-awn").phones
    second = ph.resolve_pronunciation("Siobhan", "shiv-AWN").phones
    assert [p for p in first if p[-1] == "1"] != [p for p in second if p[-1] == "1"]
    assert second[-2] == "AO1"


def test_spaces_and_hyphens_both_split_syllables(ph):
    a = ph.resolve_pronunciation("Domovoi", "DOH-moe-voy").phones
    assert ph.resolve_pronunciation("Domovoi", "doh moe voy").phones == a
    assert ph.resolve_pronunciation("Domovoi", "DOH moe VOY").phones == a  # later capitals: lighter


def test_an_unstressed_uh_is_a_schwa(ph):
    assert ph.resolve_pronunciation("Domovoi", "DOM-uh-voy").phones == ("D", "AA1", "M", "AH0", "V", "OY2")


# 2026-10-12: "Camryn = kamren" (and "Kam-ren") for a name said
# like Cameron. The same results are golden cases (say_it_like-008..013),
# which the Kotlin port is held to.
@pytest.mark.parametrize("say,phones,en", [
    ("KAM-ren", "K AE1 M R AH0 N", "kˈamɹən"),     # a light last "ren" is a schwa
    ("Kam-ren", "K AE1 M R AH0 N", "kˈamɹən"),
    ("KAM-run", "K AE1 M R AH0 N", "kˈamɹən"),
    ("kamren", "K AE1 M ER0 AH0 N", "kˈaməɹən"),   # one piece, as the model reads it: Cameron
    ("kam-REN", "K AE2 M R EH1 N", "kamɹˈɛn"),     # stressed: a full e
])
def test_camryn(ph, say, phones, en):
    e = ph.resolve_pronunciation("Camryn", say)
    assert " ".join(e.phones) == phones
    assert ph.phonemize("Camryn.", extra=[e]) == [en + "."]


@pytest.mark.parametrize("syllable,arpa", [
    ("shuh", "SH AH1"), ("zhahn", "ZH AA1 N"), ("dhuh", "DH AH1"), ("tsuh", "T S AH1"),
    ("shiv", "SH IH1 V"), ("voy", "V OY1"), ("awn", "AO1 N"), ("eer", "IH1 R"), ("zu", "Z UW1"),
    ("kowt", "K AW1 T"), ("bair", "B EH1 R"), ("chess", "CH EH1 S"), ("yoo", "Y UW1"), ("nyew", "N Y UW1"),
])
def test_the_respelling_key(ph, syllable, arpa):
    """A respelling syllable no dictionary knows goes by the key, not the
    model ("shuh" was SH UW1, so "SEER-shuh" said "SEER-shoo")."""
    assert " ".join(respell_arpa(syllable)) == arpa
    phones, src = ph.respelling_arpa(syllable)
    if src == "key":
        assert " ".join(phones) == arpa


@pytest.mark.parametrize("syllable", ["", "my", "shh", "boat'", "two-", "naive", "aeiou", "é"])
def test_the_key_reads_one_syllable_only(syllable):
    assert respell_arpa(syllable) is None


def test_dictionary_syllables_and_words_still_win(ph):
    assert ph.respelling_arpa("ren") == (["R", "EH1", "N"], "lex")
    assert ph.respelling_arpa("ts")[1] == "lex"           # no vowel: the key has nothing better
    # run together, a dictionary word with the respelling's stress: read whole
    assert " ".join(ph.resolve_pronunciation("Cameron", "CAM-er-on").phones) == "K AE1 M ER0 AH0 N"
    assert " ".join(ph.resolve_pronunciation("Sharon", "SHA-ron").phones) == "SH AE1 R AH0 N"
    # ...but not against the stress the owner wrote
    assert " ".join(ph.resolve_pronunciation("Cameron", "cam-ER-on").phones) == "K AE2 M ER1 AA2 N"


def test_a_consonant_written_on_both_sides_of_a_hyphen_is_said_once(ph):
    assert " ".join(ph.resolve_pronunciation("Jennifer", "jen-NIF-er").phones) == "JH EH2 N IH1 F ER0"


def test_the_list_beats_rules_and_weak_forms():
    p = Phonemizer(pronunciations={"live": "liv", "the": "THEE"})
    assert p.phonemize("a live show") == ["ɐ lˈɪv ʃˈəʊ"]
    assert "ðˈiː" in p.phonemize("the end")[0]


def test_matching_ignores_case_and_accents():
    p = Phonemizer(pronunciations={"Beyoncé": "bee-YON-say"})
    out = p.phonemize("Beyonce, BEYONCÉ, beyoncé.")[0]
    assert out.count("biːjˈɒnseɪ") == 3


def test_an_acronym_can_have_an_entry():
    p = Phonemizer(pronunciations={"SZA": "SIZ-uh"})
    assert p.phonemize("SZA") == ["sˈɪzə"]
    assert Phonemizer(pronunciations={}).phonemize("SZA") != ["sˈɪzə"]


def test_the_phoneme_form_is_used_as_written():
    p = Phonemizer(pronunciations={"Domovoi": "/dˈəʊməʊvɔɪ/"})
    assert p.phonemize("Domovoi's turn") == ["dˈəʊməʊvɔɪz tˈɜːn"]


@pytest.mark.parametrize("word,say,why", [
    ("", "win", "empty"),
    ("two words", "win", "one word only"),
    ("Bob", "", "say it like what"),
    ("Bob", "b0b", "plain letters"),
    ("Bob", "/wɪn", "two slashes"),
    ("Bob", "/w€n/", "don't know"),
    ("Bob", "/^/", "don't know"),
    ("Bob", "shh", "no vowel"),
])
def test_bad_entries_say_why(ph, word, say, why):
    with pytest.raises(PronunciationError, match=why):
        ph.resolve_pronunciation(word, say)


def test_a_bad_entry_leaves_the_old_list_in_force():
    p = Phonemizer(pronunciations={"Nguyen": "win"})
    with pytest.raises(PronunciationError):
        p.set_pronunciations({"Nguyen": "NOO-yen", "Bob": "b@b"})
    assert p.phonemize("Nguyen") == ["wˈɪn"]


def test_text_form_round_trips():
    text = "# comment\n\nDomovoi = DOH-moe-voy\nNguyen=win\n"
    pairs = parse_pronunciation_text(text)
    assert pairs == [("Domovoi", "DOH-moe-voy"), ("Nguyen", "win")]
    assert parse_pronunciation_text(format_pronunciation_text(pairs)) == pairs
    with pytest.raises(PronunciationError, match="line 2"):
        parse_pronunciation_text("Nguyen = win\nno equals sign here\n")


def test_keys():
    assert pronunciation_key(" Beyoncé ") == "beyonce"
    assert pronunciation_key("Jay-Z") == "jay-z"
    assert parse_say_it_like("Nguyen", "WIN").stressed == 0  # all capitals: nothing singled out


# ── data ──────────────────────────────────────────────────────────────────


def test_data_files_match_their_pinned_hashes():
    data = Path(DATA_DIR)
    lines = [ln for ln in (data / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
             if ln and not ln.startswith("#")]
    listed = set()
    for ln in lines:
        want, rel = ln.split(None, 1)
        listed.add(rel)
        assert hashlib.sha256((data / rel).read_bytes()).hexdigest() == want, rel
    on_disk = {p.relative_to(data).as_posix() for p in data.rglob("*") if p.is_file()}
    assert on_disk - {"SHA256SUMS"} == listed


def test_cmudict_licence_ships_beside_it():
    text = (Path(DATA_DIR) / "cmudict" / "LICENSE").read_text(encoding="utf-8")
    assert text.startswith("Copyright (C) 1993-2015 Carnegie Mellon University")
    assert "Redistribution and use in source and binary forms" in text


def test_no_media_provider_names_in_the_data():
    banned = ("yout" + "ube", "yt" + "-dlp", "yt" + "_dlp", "spot" + "ify")
    for p in Path(DATA_DIR).rglob("*.txt"):
        low = p.read_text(encoding="utf-8").lower()
        assert not any(b in low for b in banned), p.name


# ── robustness ────────────────────────────────────────────────────────────

ODD_INPUTS = [
    "", " ", "...", "?!", "—", "🙂🙂", "<b>bold</b>", "a" * 500, "x" * 41,
    "$123456789012345678901234567890", "99999999999999999999th", "1e10", "3/4/5/6",
    "12:99", "25:00", "-", "--5", "$", "£.", "°", "%", "Mr.", "U.S.A.S.", "AC/DC/EF",
    "\u0000​﻿", "ÆØÅ ß ł", "Привет", "日本語", "'''", "-'-", "O'Neil's", "rock'n'roll",
    "word" * 300, "1,2,3,4,5", "0.0.0.0", "192.168.1.1", "10:30:45", "1st 2nd 3rd 4th",
]


@pytest.mark.parametrize("dialect", ["en", "en-us"])
@pytest.mark.parametrize("text", ODD_INPUTS)
def test_no_input_raises(ph, text, dialect):
    for s in ph.phonemize(text, dialect=dialect):
        assert isinstance(s, str) and s
        assert unknown_symbols(s) == []
        assert phoneme_ids(s)[0] == 1 and phoneme_ids(s)[-1] == 2


def test_threads_share_one_converter(ph):
    want = ph.phonemize("Skrillex and Oluwaseun at 4:30 PM.")
    got, errors = [], []

    def run():
        try:
            for _ in range(20):
                got.append(ph.phonemize("Skrillex and Oluwaseun at 4:30 PM."))
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=run) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and all(g == want for g in got)


def test_without_onnx_runtime_unknown_words_are_spelled():
    p = Phonemizer(model=False, pronunciations=[])
    assert not p.has_model
    assert p.phonemize("hello") == ["həlˈəʊ"]
    assert p.phonemize("Skrillex")[0]  # spelled out, but it still speaks


# ─── Very long numbers (review 2026-10-12) ────────────────────────────────


@pytest.mark.parametrize("text", [
    "1" * 16000, "1" * 16000 + "%", "1" * 16000 + " km", "1" * 16000 + "°C", "x " + "1" * 4400,
    "$" + "1" * 5000, "3." + "1" * 16000, "1" * 16000 + ".5", "1" * 16000 + "th", "1," * 8000,
])
def test_a_very_long_number_is_quick_and_never_raises(text):
    import time

    from domovoi.phonemizer.normalize import prenormalize

    t0 = time.perf_counter()
    words = prenormalize(text)
    assert time.perf_counter() - t0 < 1.0, "the normalizer must stay linear on long digit runs"
    assert words.strip()


def test_a_long_number_is_read_digit_by_digit(ph):
    from domovoi.phonemizer.normalize import prenormalize

    assert prenormalize("7" * 31).split() == ["seven"] * 31
    assert prenormalize("$" + "1" * 18).split()[-1] == "dollars"        # 30 digits and fewer: as before
    assert ph.phonemize("1" * 4400)[0].count("wˈɒn") == 4400


def test_a_long_reply_is_capped_per_synthesis_call(monkeypatch):
    from domovoi.clients import tts

    seen = []
    monkeypatch.setattr(tts, "_piper_voice", lambda ref: type("V", (), {
        "sample_rate": 22050, "dialect": "en", "synthesize_pcm": lambda self, s, speed: b"\x01\x00" * 10})())
    monkeypatch.setattr(tts, "_phonemize", lambda text, dialect="en": seen.append(text) or ["hˈaɪ"])
    sentence = "This is a sentence that goes on. "
    tts._synth_piper_sync(sentence * 1000, "en_US-norman-medium", 1.0)
    assert len(seen[0]) <= tts.MAX_SPOKEN_CHARS and seen[0].endswith("goes on.")
    tts._synth_piper_sync("short", "en_US-norman-medium", 1.0)
    assert seen[1] == "short"


@pytest.mark.parametrize("word", [",", "?", ".", ";", ":", "!"])
def test_punctuation_is_not_a_word(word):
    with pytest.raises(PronunciationError, match="one word only"):
        pronunciation_key(word)


def test_twelve_syllables_and_no_more(ph):
    twelve = "-".join(["la"] * 12)
    assert len(ph.resolve_pronunciation("Bob", twelve).pieces) == 12
    with pytest.raises(PronunciationError, match="at most 12 syllables"):
        ph.resolve_pronunciation("Bob", twelve + "-la")


# ── espeak's American set ("en-us") ───────────────────────────────────────


@pytest.mark.parametrize(("voice", "dialect"), [
    ("en", "en"), ("en-us", "en-us"), ("EN-US", "en-us"), ("en_US", "en-us"), (" en ", "en"),
    ("en-gb-x-rp", None), ("de", None), ("", None), (None, None)])
def test_the_set_comes_from_the_voice_config(voice, dialect):
    assert dialect_for_espeak_voice(voice) == dialect


def test_an_unknown_set_is_refused(ph):
    with pytest.raises(ValueError, match="no phoneme set"):
        ph.phonemize("hello", dialect="de")


@pytest.mark.parametrize(("text", "us", "en"), [
    ("car", "kˈɑːɹ", "kˈɑː"),                    # every r is said
    ("better water", "bˈɛɾɚ wˈɔːɾɚ", "bˈɛtə wˈɔːtə"),  # flap, r-coloured schwa
    ("twenty", "twˈɛnti", "twˈɛnti"),            # no flap after n
    ("dance", "dˈæns", "dˈans"),
    ("hello", "həlˈoʊ", "həlˈəʊ"),
    ("lot", "lˈɑːt", "lˈɒt"),
    ("soft", "sˈɔft", "sˈɒft"),
    ("new tune", "nˈuː tˈuːn", "njˈuː tjˈuːn"),  # no yod after n, t, d
    ("remind", "ɹᵻmˈaɪnd", "ɹɪmˈaɪnd"),          # espeak's reduced vowel
    ("wanted", "wˈɔntᵻd", "wˈɔːntɪd"),
    ("four", "fˈoːɹ", "fˈɔː"),
    ("read it again", "ɹˈiːd ɪɾ ɐɡˈɛn", "ɹˈiːd ɪt ɐɡˈɛn"),
])
def test_american_conventions(ph, text, us, en):
    assert ph.phonemize(text, dialect="en-us") == [us]
    assert ph.phonemize(text) == [en]


def test_say_it_like_entries_serve_both_sets():
    """A respelling is read in the voice's own set; the /phonemes/ form is
    the voice's own string, used as written."""
    p = Phonemizer(pronunciations=[("Domovoi", "DOH-moe-voy"), ("Bob", "/bˈɑːb/")])
    assert p.phonemize("Domovoi's Bob", dialect="en-us") == ["dˈoʊmoʊvˌɔɪz bˈɑːb"]
    assert p.phonemize("Domovoi's Bob") == ["dˈəʊməʊvˌɔɪz bˈɑːb"]


def test_a_voice_map_without_a_symbol_gets_the_nearest():
    full = default_id_map()
    small = {k: v for k, v in full.items() if k not in ("ɾ", "ᵻ", "ɚ", "ː")}
    memo = {}
    assert fit_to_map("bˈɛɾɚ ɹᵻmˈaɪnd", small, memo) == "bˈɛtəɹ ɹɪmˈaɪnd"
    assert memo == {"ɾ": "t", "ᵻ": "ɪ", "ɚ": "əɹ"}
    assert fit_to_map("fˈoːɹ", small, memo) == "fˈoɹ"          # a length mark is dropped
    assert memo["ː"] == ""
    assert fit_to_map("bˈɛɾɚ", full) == "bˈɛɾɚ"
    # Every symbol either set writes is in the shipped map: nothing to fit.
    ph = get_phonemizer()
    for d in ("en", "en-us"):
        for s in ph.phonemize("Better water, Domovoi! I'd read it again; the store's 4th floor.", dialect=d):
            assert unknown_symbols(s) == [] and fit_to_map(s, full) == s


def test_ids_with_no_sound_are_known():
    m = default_id_map()
    assert speaks_anything(phoneme_ids("hˈaɪ."))
    assert not speaks_anything(phoneme_ids(". , !"))
    assert not speaks_anything(phoneme_ids(""))
    assert m["^"] and m["$"] and m["_"]


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("2020s", "twenty twenties"),
        ("the 1990s", "the nineteen nineties"),
        ("1900s", "nineteen hundreds"),
        ("2000s", "two thousands"),
        ("2010s", "twenty tens"),
        ("80s", "eighties"),
        ("'80s", "eighties"),
        ("60s", "sixties"),
        ("1980's", "nineteen eighties"),
        ("the 90's", "the nineties"),
        ("in the 2020s.", "in the twenty twenties ."),
        ("'the 2020s'", "'the twenty twenties '"),
    ],
)
def test_decades_read_as_plural_numbers(text, said):
    from domovoi.phonemizer.normalize import prenormalize

    assert " ".join(prenormalize(text).split()) == said


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("2020", "twenty twenty"),
        ("1990", "nineteen ninety"),
        ("2005s", "two thousand five s"),
        ("3s left", "three s left"),
        ("5 s", "five s"),
        ("30 minutes", "thirty minutes"),
        ("5ms", "five milliseconds"),
        ("1.20s", "one point two zero s"),
    ],
)
def test_decade_rule_leaves_other_numbers_alone(text, said):
    from domovoi.phonemizer.normalize import prenormalize

    assert " ".join(prenormalize(text).split()) == said


# ─── "No." is the word no unless a number follows (2026-11-29) ───────────
# The house read "No problem." and "No." as "number". The abbreviation
# rules now look at what's around them; the golden fixture has these too,
# for the Kotlin port.


@pytest.mark.parametrize(("text", "said"), [
    ("No.", "No."),
    ("No problem.", "No problem."),
    ("No, not on this house.", "No, not on this house."),
    ("Okay. No announcement.", "Okay. No announcement."),
    ("No. Not on this house.", "No. Not on this house."),
    ("No. 5 on the list", "number five on the list"),
    ("Room no. 3", "Room number three"),
    ("no.12", "number twelve"),
    ("St. Louis", "saint Louis"),
    ("Visit St. Louis.", "Visit saint Louis."),
    ("Main St.", "Main street ."),
    ("Turn onto Baker St. Then go left.", "Turn onto Baker street Then go left."),
    ("Dr. Smith", "doctor Smith"),
    ("Ask Dr. Smith.", "Ask doctor Smith."),
    ("We live on Elm Dr.", "We live on Elm drive ."),
    ("Ms. Jones vs. Mr. Brown", "miz Jones versus mister Brown"),
    ("approx. 5 km", "approximately five kilometers"),
    ("min. 5 degrees", "minimum five degrees"),
    ("wait 5 min.", "wait five minutes ."),
])
def test_abbreviations_read_by_what_is_around_them(text, said):
    from domovoi.phonemizer.normalize import prenormalize

    assert " ".join(prenormalize(text).split()) == said


def test_every_fixed_reply_with_a_no_says_no():
    """Every reply string in the core that has "No." / "No " followed by
    words is said with the word no, never "number"."""
    import re

    from domovoi.phonemizer.normalize import prenormalize

    root = Path(__file__).resolve().parents[1]
    quoted = re.compile(r"""["']([^"'\n]*\bNo[.,]?\s+[a-z][^"'\n]*|No\.)["']\Z""")
    found = []
    for path in root.rglob("*.py"):
        if "tests" in path.parts:
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            for chunk in re.findall(r"""["'][^"'\n]*\bNo\b[^"'\n]*["']""", line):
                if quoted.match(chunk) and not re.search(r"\bNo\.\s*\d", chunk):
                    found.append(chunk.strip("\"'"))
    assert found, "the scan found the house's replies"
    for text in found:
        said = prenormalize(text).lower()
        assert said.count("number") == text.lower().count("number"), (text, said)


@pytest.mark.parametrize("prompt", [
    "Here's the announcement: dinner is ready. Should I send it?",
    "Should I go ahead?",
    "Your message to the Lake House says: hello. Should I send it?",
    "How long should the timer be?",
    "Which one did you mean, the kitchen or the den?",
])
def test_every_answer_cue_is_said_without_number(prompt):
    """The owner heard "…Should I send it? Say yes or no." end in
    "number": every cue (domovoi/asking.py), after any prompt, keeps its
    words, and "no" stays "no"."""
    from domovoi import asking
    from domovoi.phonemizer.normalize import normalize, prenormalize

    cues = [asking.YES_NO, asking.HOW_LONG, asking.A_TIME, *(asking.pick_cue(n) for n in (1, 2, 3, 4))]
    for cue in cues:
        text = asking.ask(None, prompt, cue)
        said = " ".join(prenormalize(text).split())
        assert "number" not in said.lower(), (text, said)
        words = [t[1] for s in normalize(text) for t in s if t[0] == "w"]
        assert words[-len(cue.split()):] == [w.strip(".,").lower() for w in cue.split()], (text, words)
