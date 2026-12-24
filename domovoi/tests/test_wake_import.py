"""Add a wake word from a file (domovoi/wake_import.py and the
``/import`` routes): the other end of Download.

* every refusal of the zip (junk, extra or missing files, paths, sizes,
  checksums) and of the model (custom operators, weights outside the file,
  subgraphs, functions, wrong shape);
* reserved and taken names;
* export → import → listed and pushable, with the card and licence notice
  travelling on;
* a word added from a file takes no recordings and no training.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import struct
import zipfile

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from domovoi import wake_import as wi
from domovoi import wake_model_card as card
from domovoi.config import settings
from domovoi.tests.conftest import requires_db

# ── a tiny ONNX writer (no onnx library here) ──────────────────────────────


def _vi(n: int) -> bytes:
    out = b""
    while n > 0x7F:
        out += bytes([n & 0x7F | 0x80])
        n >>= 7
    return out + bytes([n])


def _f(field: int, value) -> bytes:
    if isinstance(value, int):
        return _vi(field << 3) + _vi(value)
    if isinstance(value, str):
        value = value.encode()
    return _vi(field << 3 | 2) + _vi(len(value)) + value


def _tensor(name: str, dims: list[int], *, extra: bytes = b"") -> bytes:
    size = 1
    for d in dims:
        size *= d
    return (b"".join(_f(1, d) for d in dims) + _f(2, 1) + _f(8, name)
            + _f(9, struct.pack("<f", 0.001) * size) + extra)


def _node(op: str, inputs: list[str], output: str, *, extra: bytes = b"") -> bytes:
    return b"".join(_f(1, i) for i in inputs) + _f(2, output) + _f(4, op) + extra


def _value(name: str, dims: list[int]) -> bytes:
    shape = b"".join(_f(1, _f(1, d)) for d in dims)
    return _f(1, name) + _f(2, _f(1, _f(1, 1) + _f(2, shape)))


def _model(*, nodes=None, initializers=None, frames=16, opset=13, domain="",
           graph_extra: bytes = b"", model_extra: bytes = b"") -> bytes:
    """openWakeWord's little network: Flatten → Gemm → Relu → Gemm → Sigmoid."""
    if nodes is None:
        nodes = [
            _node("Flatten", ["x"], "flat"),
            _node("Gemm", ["flat", "w1", "b1"], "h", extra=_f(5, _f(1, "transB") + _f(3, 1) + _f(20, 2))),
            _node("Relu", ["h"], "r"),
            _node("Gemm", ["r", "w2", "b2"], "z", extra=_f(5, _f(1, "transB") + _f(3, 1) + _f(20, 2))),
            _node("Sigmoid", ["z"], "y"),
        ]
    if initializers is None:
        initializers = [
            _tensor("w1", [4, frames * 96]), _tensor("b1", [4]),
            _tensor("w2", [1, 4]), _tensor("b2", [1]),
        ]
    graph = (b"".join(_f(1, n) for n in nodes) + _f(2, "g")
             + b"".join(_f(5, t) for t in initializers)
             + _f(11, _value("x", [1, frames, 96])) + _f(12, _value("y", [1, 1])) + graph_extra)
    return (_f(1, 7) + _f(2, "pytorch") + _f(7, graph)
            + _f(8, (_f(1, domain) if domain else b"") + _f(2, opset)) + model_extra)


MODEL = _model()
CARD = ('# Wake word model: "hey domovoi"\n\n| | |\n|---|---|\n| Phrase | hey domovoi |\n'
        "| Recommended threshold | 0.62 (the wake sensitivity) |\n<script>x()</script>\n")
NOTICE = "# Licence notice\n\nCC BY-NC-SA 4.0\n"


def _files(model: bytes = MODEL, *, stem: str = "hey_domovoi") -> dict[str, bytes]:
    return {f"{stem}.onnx": model, "MODEL_CARD.md": CARD.encode(), "LICENSE-NOTICE.md": NOTICE.encode()}


def _zip(files: dict[str, bytes] | None = None, *, folder: str = "hey_domovoi/",
         sums: bytes | None = None, extra: dict[str, bytes] | None = None) -> bytes:
    files = _files() if files is None else files
    if sums is None:
        sums = "".join(f"{hashlib.sha256(b).hexdigest()}  {n}\n" for n, b in files.items()).encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in {**files, "SHA256SUMS": sums}.items():
            zf.writestr(folder + name, data)
        for name, data in (extra or {}).items():
            zf.writestr(name, data)
    return buf.getvalue()


def _refused(data: bytes) -> wi.Refused:
    with pytest.raises(wi.Refused) as e:
        wi.read_bundle(data)
    message = str(e.value)
    assert message.endswith(".") and "\n" not in message
    return e.value


# ── the zip ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("folder", ["hey_domovoi/", ""])
def test_a_download_zip_is_read(folder):
    b = wi.read_bundle(_zip(folder=folder))
    assert b.stem == "hey_domovoi" and b.model == MODEL and b.config is None
    assert b.card == CARD and b.notice == NOTICE
    assert b.sha256 == hashlib.sha256(MODEL).hexdigest()
    assert wi.suggested_phrase(b) == "hey domovoi"
    assert wi.suggested_threshold(b) == 0.62


def test_the_companion_config_is_allowed_only_as_a_json_object():
    files = {**_files(), "hey_domovoi.onnx.json": b'{"model": "x"}'}
    assert wi.read_bundle(_zip(files)).config == b'{"model": "x"}'
    for bad in (b"[1]", b"not json", b"\xff\xfe"):
        assert str(_refused(_zip({**_files(), "hey_domovoi.onnx.json": bad}))) == wi.WRONG_FILES


def test_junk_is_refused():
    assert str(_refused(b"not a zip at all")) == wi.NOT_A_ZIP
    assert str(_refused(b"")) == wi.NOT_A_ZIP


@pytest.mark.parametrize("name", [
    "hey_domovoi/clip_0001.wav", "hey_domovoi/run.sh", "../evil.onnx", "/etc/passwd",
    "hey_domovoi/../x", "a/b/c.md", "other/MODEL_CARD.md", "C:\\evil", "hey_domovoi/sub/",
    "hey_domovoi/second.onnx",
])
def test_any_other_member_is_refused(name):
    assert str(_refused(_zip(extra={name: b"x"}))) == wi.WRONG_FILES


@pytest.mark.parametrize("missing", ["MODEL_CARD.md", "LICENSE-NOTICE.md", "hey_domovoi.onnx"])
def test_a_missing_file_is_refused(missing):
    files = _files()
    del files[missing]
    assert str(_refused(_zip(files))) == wi.WRONG_FILES


@pytest.mark.parametrize("stem", ["Bad Name", "a.b", "x" * 81])
def test_a_model_file_named_oddly_is_refused(stem):
    assert str(_refused(_zip(_files(stem=stem)))) == wi.WRONG_FILES


def test_an_encrypted_member_is_refused():
    data = bytearray(_zip())
    at = data.index(b"PK\x01\x02")       # the first central directory entry
    data[at + 8] |= 1
    assert str(_refused(bytes(data))) == wi.WRONG_FILES


def test_a_damaged_member_is_refused():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        for name, blob in {**_files(), "SHA256SUMS": b"x"}.items():
            zf.writestr(name, blob)
    data = buf.getvalue().replace(b"CC BY-NC-SA", b"CC BY-NC-SB")
    assert str(_refused(data)) == wi.DAMAGED


def test_sizes_and_counts_are_limited(monkeypatch):
    big = _refused(b"x" * (wi.MAX_ZIP_BYTES + 1))
    assert str(big) == wi.TOO_BIG and big.status == 413
    for files in (
        _files(b"\0" * (wi.MAX_MODEL_BYTES + 1)),                        # small zipped, big unpacked
        {**_files(), "MODEL_CARD.md": b"a" * (wi.MAX_DOC_BYTES + 1)},
        {**_files(), "hey_domovoi.onnx.json": b" " * (wi.MAX_CONFIG_BYTES + 1)},
    ):
        e = _refused(_zip(files))
        assert str(e) == wi.TOO_BIG and e.status == 413
    assert str(_refused(_zip(extra={f"hey_domovoi/{i}": b"" for i in range(20)}))) == wi.WRONG_FILES


def test_checksums_must_match_every_file():
    good = "".join(f"{hashlib.sha256(b).hexdigest()}  {n}\n" for n, b in _files().items())
    lines = good.splitlines(keepends=True)
    for sums in (
        good.replace(good[0], "0" if good[0] != "0" else "1", 1),     # a wrong digest
        "".join(lines[1:]),                                           # a file unlisted
        good + lines[0],                                              # listed twice
        good + "0" * 64 + "  extra.bin\n",                            # names a file not there
        "nonsense\n",
    ):
        assert str(_refused(_zip(sums=sums.encode()))) == wi.CHANGED
    # sha256sum's binary marker, as the published release writes it.
    assert wi.read_bundle(_zip(sums=good.replace("  ", " *").encode()))


# ── the model ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("model,message", ids=lambda v: "" if isinstance(v, bytes) else None, argvalues=[
    (b"ONNX-not-really", wi.NOT_PLAIN),
    (b"", wi.NOT_PLAIN),
    (MODEL[:-3], wi.NOT_PLAIN),
    (_model(nodes=[_node("Loop", ["x"], "y")]), wi.CUSTOM),
    (_model(nodes=[_node("ConstantOfShape", ["x"], "y")]), wi.CUSTOM),
    (_model(nodes=[_node("Relu", ["x"], "y", extra=_f(7, "com.example"))]), wi.CUSTOM),
    (_model(domain="com.example"), wi.CUSTOM),
    (_model(model_extra=_f(8, _f(1, "ai.onnx.contrib") + _f(2, 1))), wi.CUSTOM),
    # weights kept in another file
    (_model(initializers=[_tensor("w1", [1], extra=_f(13, _f(1, "location") + _f(2, "../x")))]),
     wi.EXTERNAL),
    (_model(initializers=[_tensor("w1", [1], extra=_f(14, 1))]), wi.EXTERNAL),
    # ... also inside a node's constant
    (_model(nodes=[_node("Constant", [], "y", extra=_f(5, _f(1, "value") + _f(5, _tensor(
        "v", [1], extra=_f(14, 1))) + _f(20, 4)))]), wi.EXTERNAL),
    # subgraphs, functions, training graphs, a second graph, sparse weights
    (_model(nodes=[_node("Identity", ["x"], "y", extra=_f(5, _f(1, "g") + _f(6, b"")))]), wi.NOT_PLAIN),
    (_model(model_extra=_f(25, b"")), wi.NOT_PLAIN),
    (_model(model_extra=_f(20, b"")), wi.NOT_PLAIN),
    (_model(model_extra=_f(7, b"")), wi.NOT_PLAIN),
    (_model(graph_extra=_f(15, b"")), wi.NOT_PLAIN),
    (_model(opset=99), wi.NOT_PLAIN),
    (_model(initializers=[_f(1, 100000) + _f(1, 100000) + _f(2, 1) + _f(8, "w1")]), wi.TOO_HEAVY),
])
def test_a_model_that_is_not_plain_is_refused(model, message):
    with pytest.raises(wi.Refused) as e:
        wi.check_model(model)
    assert str(e.value) == message
    assert str(_refused(_zip(_files(model)))) == message


def _bomb(n: int) -> bytes:
    """``[n,1] + [1,n]``: two small weights that broadcast to n × n."""
    return _model(
        nodes=[_node("Flatten", ["x"], "flat"), _node("MatMul", ["flat", "w"], "s"),
               _node("Add", ["a", "s"], "a1"), _node("Add", ["a1", "b"], "big"),
               _node("ReduceMean", ["big"], "m"), _node("Sigmoid", ["m"], "y")],
        initializers=[_tensor("w", [1536, 1]), _tensor("a", [n, 1]), _tensor("b", [1, n])])


def test_a_small_model_that_would_eat_a_room_s_memory_is_refused():
    wi.check_model(_bomb(100))
    for n in (1100, 20000):
        with pytest.raises(wi.Refused) as e:
            wi.check_model(_bomb(n))
        assert str(e.value) == wi.TOO_HEAVY
    # Many middling steps add up too.
    chain = [_node("Add", ["a", "b"], "m0")]
    chain += [_node("Relu", [f"m{i}"], f"m{i + 1}") for i in range(30)]
    with pytest.raises(wi.Refused) as e:
        wi.check_model(_model(nodes=chain, initializers=[_tensor("a", [700, 1]), _tensor("b", [1, 700])]))
    assert str(e.value) == wi.TOO_HEAVY


def test_one_name_means_one_weight():
    twice = [_tensor("w1", [4, 1536]), _tensor("w1", [1]), _tensor("b1", [4]),
             _tensor("w2", [1, 4]), _tensor("b2", [1])]
    with pytest.raises(wi.Refused):
        wi.check_model(_model(initializers=twice))


# ── the review's two ways past the size check (#168 re-review) ─────────────


def _attr(name: str, kind: int, *values: bytes) -> bytes:
    return _f(5, _f(1, name) + b"".join(values) + _f(20, kind))


def _blow_up(n: int, shrink: bytes) -> bytes:
    """``m + w`` is meant to look like ``[n,1]`` to a checker and be
    ``[n,n]`` to the runtime."""
    return _model(
        nodes=[shrink, _node("Add", ["m", "w"], "big"), _node("ReduceMean", ["big"], "s"),
               _node("ReduceMean", ["x"], "xm", extra=_attr("keepdims", 2, _f(3, 1))),
               _node("Flatten", ["xm"], "xf"), _node("Mul", ["s", "xf"], "z"),
               _node("ReduceMean", ["z"], "z2"), _node("Sigmoid", ["z2"], "y")],
        initializers=[_tensor("w", [n, 1]), _tensor("c", [n, 1, 1])])


# A: "axes" carries ints=[1,2] and also i=1.
_TWO_FIELDS = _node("ReduceMean", ["c"], "m", extra=(
    _attr("axes", 7, _f(8, 1), _f(8, 2), _f(3, 1)) + _attr("keepdims", 2, _f(3, 0))))
# B: keepdims = 2**65, which a 64-bit parser reads as 0.
_TOO_WIDE = _node("ReduceMean", ["w"], "m", extra=(
    _attr("axes", 7, _f(8, 1)) + _attr("keepdims", 2, _f(3, 1 << 65))))


@pytest.mark.parametrize("shrink", [_TWO_FIELDS, _TOO_WIDE], ids=["two-fields", "65-bit"])
@pytest.mark.parametrize("n", [100, 20000, 200000])
def test_an_attribute_the_runtime_would_read_differently_is_refused(shrink, n):
    with pytest.raises(wi.Refused) as e:
        wi.check_model(_blow_up(n, shrink))
    assert str(e.value) == wi.NOT_PLAIN


_KEEP = _attr("keepdims", 2, _f(3, 1))


@pytest.mark.parametrize("op,attrs", [
    ("ReduceMean", _f(5, _f(1, "keepdims") + _f(3, 1))),                    # no type
    ("ReduceMean", _f(5, _f(1, "keepdims") + _f(20, 2))),                   # no value
    ("ReduceMean", _attr("keepdims", 7, _f(3, 1))),                         # the other field
    ("ReduceMean", _attr("keepdims", 2, _f(3, 1), _f(3, 0))),               # twice
    ("ReduceMean", _KEEP + _KEEP),
    ("ReduceMean", _attr("noop_with_empty_axes", 2, _f(3, 1))),             # unknown
    ("ReduceMean", _attr("axes", 7)),
    ("Flatten", _attr("axes", 7, _f(8, 1))),                                # another op's
    ("Relu", _KEEP),
    ("ReduceMean", _f(5, _f(1, "keepdims") + _f(1, "axes") + _f(3, 1) + _f(20, 2))),
])
def test_only_each_operator_s_own_attributes_are_read(op, attrs):
    wi.check_model(_model(nodes=[_node("ReduceMean", ["x"], "y", extra=_KEEP)]))
    with pytest.raises(wi.Refused) as e:
        wi.check_model(_model(nodes=[_node(op, ["x"], "y", extra=attrs)]))
    assert str(e.value) == wi.NOT_PLAIN


def test_reading_counts_as_work():
    """250 nodes that each read 92,160 values and write one."""
    nodes = [_node("Flatten", ["x"], "flat"), _node("Mul", ["flat", "w"], "big")]
    nodes += [_node("ReduceMean", ["big"], f"r{i}") for i in range(250)]     # 92,160 each
    nodes += [_node("Sigmoid", ["r0"], "y")]
    with pytest.raises(wi.Refused) as e:
        wi.check_model(_model(nodes=nodes, initializers=[_tensor("w", [60, 1])]))
    assert str(e.value) == wi.TOO_HEAVY


@pytest.mark.parametrize("flag", [2, -1, 256, 1 << 32, (1 << 32) + 1])
def test_a_yes_or_no_setting_is_only_yes_or_no(flag):
    """onnxruntime keeps a dimension only for exactly 1: with 2 the checker
    saw [7000, 1] where the runtime made [7000], and then 7000 x 7000."""
    value = _f(3, flag & (1 << 64) - 1)
    reduce = _node("ReduceMean", ["a"], "r", extra=_attr("axes", 7, _f(8, 1)) + _attr("keepdims", 2, value))
    blow = _model(nodes=[reduce, _node("Add", ["r", "a"], "big")], initializers=[_tensor("a", [300, 1])])
    gemms = [_model(nodes=[_node("Gemm", ["x2", "x2"], "y", extra=_attr(name, 2, value))],
                    initializers=[_tensor("x2", [2, 2])]) for name in ("transA", "transB")]
    for model in (blow, *gemms):
        with pytest.raises(wi.Refused) as e:
            wi.check_model(model)
        assert str(e.value) == wi.NOT_PLAIN


@pytest.mark.parametrize("model", [
    _model(initializers=[_tensor("w1", [4, 1536]), _tensor("b1", [4]), _tensor("w2", [1, 4]),
                         _tensor("b2", [1]), _tensor("empty", [0, 5])]),
    _model(nodes=[_node("LayerNormalization", ["x", "x"], "y", extra=_f(2, "mean"))]),
    _model(nodes=[_node("ReduceMean", ["x"], "y", extra=_attr("axes", 7, _f(8, 1), _f(8, 1)))]),
], ids=["empty-tensor", "two-outputs", "axis-twice"])
def test_shapes_the_checker_would_get_wrong_are_refused(model):
    with pytest.raises(wi.Refused) as e:
        wi.check_model(model)
    assert str(e.value) == wi.NOT_PLAIN


def test_a_model_too_slow_to_keep_up_is_refused(monkeypatch):
    monkeypatch.setattr(wi, "PROBE_RUN_SEC", 0.0)
    with pytest.raises(wi.Refused) as e:
        wi.probe_model(MODEL)
    assert str(e.value) == wi.WONT_RUN


def _trainer_model(frames: int, layer: int = 32) -> bytes:
    """openWakeWord's export as it really is: the layer norm written out."""
    gemm = _attr("alpha", 1, _vi(2 << 3 | 5) + struct.pack("<f", 1.0)) + _attr("transB", 2, _f(3, 1))
    last = _attr("axes", 7, _f(8, (1 << 64) - 1)) + _KEEP
    two = _attr("value", 4, _f(5, _tensor("two", [])))
    nodes = [
        _node("Flatten", ["x"], "flat", extra=_attr("axis", 2, _f(3, 1))),
        _node("Gemm", ["flat", "w1", "b1"], "h", extra=gemm),
        _node("ReduceMean", ["h"], "mean", extra=last),
        _node("Sub", ["h", "mean"], "d"),
        _node("Constant", [], "p", extra=two),
        _node("Pow", ["d", "p"], "sq"),
        _node("ReduceMean", ["sq"], "var", extra=last),
        _node("Add", ["var", "eps"], "ve"), _node("Sqrt", ["ve"], "std"),
        _node("Div", ["d", "std"], "nd"), _node("Mul", ["nd", "g"], "sc"),
        _node("Add", ["sc", "bias"], "ln"), _node("Relu", ["ln"], "r"),
        _node("Gemm", ["r", "w2", "b2"], "z", extra=gemm),
        _node("Sigmoid", ["z"], "y"),
    ]
    weights = [_tensor("w1", [layer, frames * 96]), _tensor("b1", [layer]), _tensor("eps", []),
               _tensor("g", [layer]), _tensor("bias", [layer]), _tensor("w2", [1, layer]),
               _tensor("b2", [1])]
    return _model(nodes=nodes, initializers=weights, frames=frames)


@pytest.mark.parametrize("frames", [16, 256])      # 1,536 and 24,576 input values
def test_the_trainer_s_models_pass_both_checks(frames):
    model = _trainer_model(frames)
    wi.check_model(model)
    wi.probe_model(model)


def test_the_probe_has_a_memory_limit_of_its_own():
    """With the structure check out of the way, the run itself is bounded."""
    wi.probe_model(_bomb(100))
    with pytest.raises(wi.Refused):
        wi.probe_model(_bomb(12000))     # 576 MB in one tensor


def test_a_probe_that_cannot_limit_itself_refuses(monkeypatch):
    monkeypatch.setattr(wi, "_PROBE", wi._PROBE.replace('startswith("linux")', 'startswith("no")')
                        .replace('== "win32"', '== "no"').replace('!= "darwin"', '!= "no"'))
    if __import__("sys").platform == "darwin":
        pytest.skip("macOS is watched by the parent")
    with pytest.raises(wi.Refused) as e:
        wi.probe_model(MODEL)
    assert str(e.value) == wi.CANT_CHECK


@pytest.mark.parametrize("card_says,got", [("0.0001", 0.3), ("1.0", 0.95), ("0.62", 0.62), ("nan", 0.7)])
def test_the_card_cannot_set_an_extreme_sensitivity(card_says, got):
    bundle = wi.Bundle("w", b"", None, f"| Recommended threshold | {card_says} |", "", "")
    assert wi.suggested_threshold(bundle) == got


def test_a_declared_intermediate_shape_and_a_gap_in_the_inputs_are_refused():
    for model in (
        _model(graph_extra=_f(13, _value("flat", [1, 1]))),
        _model(nodes=[_node("Gemm", ["x", "", "w1"], "y")]),
    ):
        with pytest.raises(wi.Refused) as e:
            wi.check_model(model)
        assert str(e.value) == wi.NOT_PLAIN


def test_the_probe_runs_a_wake_word_and_refuses_the_wrong_shape():
    wi.check_model(MODEL)
    wi.probe_model(MODEL)
    wi.probe_model(_model(frames=28))     # a longer phrase's window
    wrong_shape = _model(nodes=[_node("Relu", ["x"], "y")], initializers=[])
    wi.check_model(wrong_shape)
    with pytest.raises(wi.Refused) as e:
        wi.probe_model(wrong_shape)
    assert str(e.value) == wi.WONT_RUN
    # Weights that don't fit the input are caught before anything runs.
    with pytest.raises(wi.Refused):
        wi.check_model(_model(initializers=[_tensor("w1", [4, 7]), _tensor("b1", [4]),
                                            _tensor("w2", [1, 4]), _tensor("b2", [1])]))


def test_a_probe_that_cannot_answer_refuses(monkeypatch):
    monkeypatch.setattr(wi, "PROBE_TIMEOUT_SEC", 0.001)
    with pytest.raises(wi.Refused) as e:
        wi.probe_model(MODEL)
    assert str(e.value) == wi.CANT_CHECK


# ── the core routes ────────────────────────────────────────────────────────


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    models = tmp_path / ".domovoi" / "wake_models"
    models.mkdir(parents=True)
    monkeypatch.setattr(settings, "wake_models_dir", str(models))
    monkeypatch.setattr(settings, "wake_clips_dir", str(tmp_path / ".domovoi" / "wake_clips"))
    return models


@pytest.fixture
def clean_words():
    async def _truncate() -> None:
        from domovoi.db.session import session_scope

        async with session_scope() as s:
            await s.execute(text("TRUNCATE wake_words RESTART IDENTITY CASCADE"))

    asyncio.run(_truncate())


class _Posted:
    def __init__(self, data: bytes) -> None:
        self.data = data

    async def body(self) -> bytes:
        return self.data


def _import(data: bytes, name: str, phrase: str = "hey domovoi", threshold: float = 0.62):
    from domovoi import main

    return asyncio.run(main.admin_wake_import(_Posted(data), name, phrase, threshold))


def _check(data: bytes) -> dict:
    from domovoi import main

    return asyncio.run(main.admin_wake_import_check(_Posted(data)))


async def _words() -> list[dict]:
    from domovoi.db.repositories import WakeWordsRepository
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        return await WakeWordsRepository(s).all()


@requires_db
def test_check_shows_the_card_and_adds_nothing(dirs, clean_words):
    out = _check(_zip())
    assert out["card"] == CARD and out["notice"] == NOTICE
    assert (out["name"], out["phrase"], out["threshold"]) == ("Hey Domovoi", "hey domovoi", 0.62)
    assert out["name_problem"] is None
    assert asyncio.run(_words()) == [] and list(dirs.iterdir()) == []
    with pytest.raises(HTTPException) as e:
        _check(b"junk")
    assert e.value.status_code == 422 and e.value.detail == wi.NOT_A_ZIP


@requires_db
@pytest.mark.parametrize("name", ["Hey Jarvis", "Domovoi V1", "Domovoi V1 Tuned"])
def test_reserved_names_are_refused_and_another_name_works(dirs, clean_words, name):
    with pytest.raises(HTTPException) as e:
        _import(_zip(), name)
    assert e.value.status_code == 409 and "pick another name" in e.value.detail
    assert asyncio.run(_words()) == [] and list(dirs.iterdir()) == []
    assert _import(_zip(), f"My {name}")["slug"].startswith("my_")


@requires_db
@pytest.mark.parametrize("name,slug", [("Alexa", "alexa_house"), ("timer", "timer_house"),
                                       ("Silero vad", "silero_vad_house")])
def test_a_stock_models_name_is_the_households_to_use(dirs, clean_words, name, slug):
    out = _import(_zip(), name)
    assert (out["name"], out["slug"]) == (name, slug)
    assert (dirs / f"{slug}.onnx").is_file()


@requires_db
def test_taken_names_and_files_are_refused_without_overwriting(dirs, clean_words):
    _import(_zip(), "Porch")
    before = (dirs / "porch.onnx").read_bytes()
    other = _zip(_files(_model(frames=20)))
    for name in ("Porch", "porch", "Porch!"):
        with pytest.raises(HTTPException) as e:
            _import(other, name)
        assert e.value.status_code == 409
    assert (dirs / "porch.onnx").read_bytes() == before
    (dirs / "left_over.onnx").write_bytes(b"keep")
    with pytest.raises(HTTPException) as e:
        _import(other, "Left over")
    assert e.value.status_code == 409 and (dirs / "left_over.onnx").read_bytes() == b"keep"


@requires_db
@pytest.mark.parametrize("name,phrase", [("  ", "hey"), ("A\x00B", "hey"), ("A", 'x"; rm'), ("A", "")])
def test_bad_names_and_phrases_are_refused(dirs, clean_words, name, phrase):
    with pytest.raises(HTTPException) as e:
        _import(_zip(), name, phrase)
    assert e.value.status_code == 422
    assert asyncio.run(_words()) == []


@requires_db
def test_a_file_that_cannot_be_saved_leaves_no_word(dirs, clean_words, monkeypatch):
    def _full(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(card, "write_import", _full)
    with pytest.raises(HTTPException) as e:
        _import(_zip(), "Porch")
    assert e.value.status_code == 500 and "disk full" not in e.value.detail
    assert asyncio.run(_words()) == [] and list(dirs.iterdir()) == []


@requires_db
def test_export_then_import_is_listed_and_pushable(dirs, clean_words, monkeypatch):
    from fastapi.testclient import TestClient

    from domovoi import main
    from domovoi.db.repositories import WakeWordsRepository
    from domovoi.db.session import session_scope
    from web.backend.main import app as web_app

    # Another house: a trained word, downloaded.
    (dirs / "house_word.onnx").write_bytes(MODEL)

    async def _trained() -> int:
        async with session_scope() as s:
            repo = WakeWordsRepository(s)
            wid = await repo.create(name="House word", slug="house_word", phrase="hey domovoi",
                                    threshold=0.62)
            await repo.mark_ready(wid, "house_word", 0)
            return wid

    wid = asyncio.run(_trained())
    zipped = asyncio.run(main.admin_wake_export(wid)).body

    seen = _check(zipped)
    assert seen["phrase"] == "hey domovoi" and seen["threshold"] == 0.62
    added = _import(zipped, "Visitor", seen["phrase"], seen["threshold"])

    assert (dirs / "visitor.onnx").read_bytes() == MODEL
    manifest = asyncio.run(main.wake_models_manifest())
    assert manifest["visitor.onnx"] == hashlib.sha256(MODEL).hexdigest()
    assert not any(k.endswith(".import") for k in manifest)

    with TestClient(web_app, headers={"X-Requested-With": "domovoi-tests"}) as client:
        row = next(w for w in client.get("/api/wake-words").json() if w["id"] == added["id"])
        assert (row["status"], row["model_ref"], row["imported"]) == ("ready", "visitor", True)
        assert row["threshold"] == pytest.approx(0.62)
        # Used as it is: never trained over.
        for path in ("train", "synthetic-copy"):
            r = client.post(f"/api/wake-words/{added['id']}/{path}")
            assert r.status_code == 409 and "added from a file" in r.json()["detail"]

    # Pushable like any trained word.
    pushed: list[str] = []

    class _Room:
        async def request_set_wake_word(self, *, slug, threshold=None, words=None):
            pushed.append(slug)

    async def _words_with_main(room_id, slug):
        return [slug], [{"slug": slug}]

    async def _chosen(*a, **k):
        return None

    from domovoi import wake_default

    monkeypatch.setattr(main, "_live_device", lambda room_id: _Room())
    monkeypatch.setattr(main, "_require_declared", lambda *a: None)
    monkeypatch.setattr(main, "_room_words_with_main", _words_with_main)
    monkeypatch.setattr(wake_default, "mark_chosen", _chosen)
    asyncio.run(main.admin_wake_push(main._AdminWakePushBody(room_id="kitchen", wake_word_id=added["id"])))
    assert pushed == ["visitor"]

    # Passed on again, the card and notice are the ones it came with.
    again = wi.read_bundle(asyncio.run(main.admin_wake_export(added["id"])).body)
    assert again.card == seen["card"] and again.notice == seen["notice"]


@requires_db
def test_an_added_word_takes_no_recordings_and_delete_removes_its_files(dirs, clean_words, monkeypatch):
    from fastapi.testclient import TestClient

    import web.backend.api.wake_words as wake_api
    from domovoi import main
    from web.backend.main import app as web_app

    added = _import(_zip(), "Porch")

    class _Room:
        wake_recording = None

    monkeypatch.setattr(main, "_live_device", lambda room_id: _Room(), raising=True)
    monkeypatch.setattr(main, "_require_declared", lambda *a: None)
    # The route's state, set here: the app has it only once another test has
    # started it, so this one failed alone or in another order.
    for name, value in (("active_sessions", {"kitchen": _Room()}), ("satellite_mic_enabled", {}),
                        ("active_dropins", {})):
        monkeypatch.setattr(main.app.state, name, value, raising=False)
    with pytest.raises(HTTPException) as e:
        asyncio.run(main.admin_wake_record_start(
            main._AdminWakeRecordStartBody(room_id="kitchen", wake_word_id=added["id"])))
    assert e.value.status_code == 409 and "added from a file" in e.value.detail

    async def _unreachable(*a, **k):
        return 0, None

    monkeypatch.setattr(wake_api, "post_admin", _unreachable)
    with TestClient(web_app, headers={"X-Requested-With": "domovoi-tests"}) as client:
        assert client.delete(f"/api/wake-words/{added['id']}").status_code == 204
    assert list(dirs.iterdir()) == []


@requires_db
def test_an_added_word_is_never_loaded_to_be_scored(dirs, clean_words, monkeypatch):
    from domovoi import main, wake_eval

    added = _import(_zip(), "Porch")
    monkeypatch.setattr(wake_eval, "load_model", lambda *a, **k: pytest.fail("loaded"))
    with pytest.raises(HTTPException) as e:
        asyncio.run(main.admin_wake_score(main._AdminWakeScoreBody(wake_word_id=added["id"])))
    assert e.value.status_code == 409 and "added from a file" in e.value.detail


@requires_db
@pytest.mark.parametrize("end", [".onnx.json", ".import"])
def test_a_left_over_companion_file_is_not_replaced(dirs, clean_words, end):
    (dirs / f"porch{end}").write_bytes(b"keep")
    with pytest.raises(HTTPException) as e:
        _import(_zip(), "Porch")
    assert e.value.status_code == 409 and (dirs / f"porch{end}").read_bytes() == b"keep"


def test_the_note_of_a_replaced_model_is_ignored(dirs):
    (dirs / "w.onnx").write_bytes(MODEL)
    card.write_import("w", model_sha256=hashlib.sha256(MODEL).hexdigest(), card="c", notice="n")
    assert card.imported("w")["card"] == "c"
    (dirs / "w.onnx").write_bytes(b"retrained")
    assert card.imported("w") is None


# ── the web hop ────────────────────────────────────────────────────────────


@requires_db
def test_the_web_hop_passes_the_file_and_the_refusals_through(monkeypatch):
    from fastapi.testclient import TestClient

    import web.backend.api.wake_words as wake_api
    from domovoi import admin_auth
    from web.backend.main import app as web_app

    # The tier is pinned by the route auth matrix; this is about the file.
    monkeypatch.setitem(web_app.dependency_overrides, admin_auth.require_admin_security, lambda: None)
    calls: list[tuple] = []

    async def _fake(path, content, params=None, timeout=90.0, headers=None):
        calls.append((path, content, params))
        return 409, {"detail": "pick another name."}

    monkeypatch.setattr(wake_api, "post_admin_raw", _fake)
    body = b"z" * (2 * 1024 * 1024)       # past the 1 MiB default body limit
    with TestClient(web_app, headers={"X-Requested-With": "domovoi-tests"}) as client:
        r = client.post("/api/wake-words/import/check", content=body)
        assert r.status_code == 409 and r.json() == {"detail": "pick another name."}
        client.post("/api/wake-words/import?name=A&phrase=hey&threshold=0.5", content=body)
        assert client.post("/api/wake-words/import/check",
                           content=b"z" * (wi.MAX_ZIP_BYTES + 1)).status_code == 413
    assert calls == [
        ("/v1/admin/wake/import/check", body, None),
        ("/v1/admin/wake/import", body, {"name": "A", "phrase": "hey", "threshold": 0.5}),
    ]


def test_the_page_shows_the_card_as_text_and_hides_what_an_added_word_cannot_do():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2] / "web" / "static" / "settings.jsx").read_text("utf-8")
    block = src[src.index("const AddWakeWordFromFile"):src.index("const wakeModelMadeFrom")]
    assert "dangerouslySetInnerHTML" not in block and "innerHTML" not in block
    assert "{found.info.card}</pre>" in block and "{found.info.notice}</pre>" in block
    for guard in ("!synthetic && !w.imported && (", "trainable && !w.imported && ("):
        assert guard in src
