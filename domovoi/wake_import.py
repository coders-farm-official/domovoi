"""Add a wake word from a file (Settings → Voice → Wake words).

The file is the zip the Download button makes (``domovoi/wake_model_card.py``),
from this house or any other, so it is a stranger's file until proven
otherwise: what it holds becomes a model every room device loads. Nothing
is unpacked by name. :func:`read_bundle` reads only the five known files,
each into memory under its own size limit, and refuses anything else;
:func:`check_model` walks the model's protobuf without any ONNX library and
allows only the plain operators openWakeWord's trainer writes (no custom
domains, no weights kept in other files, no subgraphs or functions); then
:func:`probe_model` loads and runs it once in a throwaway process with a
time limit.

What no check here can tell: what phrase really wakes the model, how often
it wakes by mistake, or whether its model card is true.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import re
import subprocess
import sys
import threading
import zipfile
from dataclasses import dataclass

MAX_ZIP_BYTES = 6 * 1024 * 1024
# A trained word is about 200 KB; openWakeWord's own are about 1 MB.
MAX_MODEL_BYTES = 4 * 1024 * 1024
MAX_CONFIG_BYTES = 64 * 1024
MAX_DOC_BYTES = 256 * 1024
MAX_SUMS_BYTES = 4 * 1024
MAX_ENTRIES = 6          # five files and, from a re-zipped folder, the folder

DOCS = ("MODEL_CARD.md", "LICENSE-NOTICE.md")
_STEM_RE = re.compile(r"^[a-z0-9_]{1,80}\Z")
_SUMS_RE = re.compile(r"^([0-9a-f]{64}) [ *]?([A-Za-z0-9_.-]{1,100})\Z")

# The graph openWakeWord's trainer exports (Flatten, Gemm, a layer norm
# written out as arithmetic, Relu, Sigmoid), plus the near neighbours a newer
# exporter writes for the same network. Broadcasting and matrix products can
# still build a huge tensor from two small ones, so every node's output size
# and work are bounded too (:func:`_check_cost`).
ALLOWED_OPS = frozenset({
    "Add", "Constant", "Div", "Flatten", "Gemm", "Identity", "LayerNormalization",
    "MatMul", "Mul", "Pow", "ReduceMean", "Relu", "Sigmoid", "Sqrt", "Sub",
})
_ONNX_DOMAINS = ("", "ai.onnx")
MAX_OPSET = 17
_MAX_NODES = 256
_MAX_TENSOR_ELEMENTS = 2_000_000
# What a room device is asked for, per 80 ms of audio. openWakeWord's trainer
# makes 1,536 to 24,576 input values and layers of 32: well under these.
_MAX_OUTPUT_ELEMENTS = 1_000_000     # any one node's output
_MAX_COST = 8_000_000                # all outputs plus multiply-adds
_MAX_FIELDS = 200_000
_TENSOR_TYPES = frozenset({1, 6, 7, 9, 10, 11})   # float, int32/64, bool, float16, double

NOT_A_ZIP = "That file isn't a wake word zip."
DAMAGED = "That zip is damaged; download it again."
WRONG_FILES = ("That zip isn't a wake word download: it must hold only the model, "
               "SHA256SUMS, MODEL_CARD.md and LICENSE-NOTICE.md.")
TOO_BIG = "That file is too big to be a wake word."
CHANGED = "The files in that zip don't match its checksums, so it was not added."
NOT_PLAIN = "That model isn't a plain wake word model, so it was not added."
EXTERNAL = "That model reads data from other files, so it was not added."
CUSTOM = "That model needs custom code to run, so it was not added."
TOO_HEAVY = "That model is too heavy for a room device to run, so it was not added."
WONT_RUN = "That model doesn't run as a wake word model, so it was not added."
CANT_CHECK = "The server couldn't check that model, so it was not added."


class Refused(Exception):
    """One plain sentence for the person, with an HTTP status."""

    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Bundle:
    stem: str                # the model's name in the zip, not a path
    model: bytes
    config: bytes | None
    card: str
    notice: str
    sha256: str


# ── the zip ──────────────────────────────────────────────────────────────

def _entry_parts(info: zipfile.ZipInfo) -> tuple[str, str]:
    """``(folder, file name)`` of a member; refused unless it is a plain
    file name, or one inside a single folder."""
    name = info.filename
    if name != info.orig_filename or "\\" in name or ":" in name or any(ord(c) < 32 for c in name):
        raise Refused(WRONG_FILES)
    parts = name.split("/")
    if len(parts) > 2 or any(p in ("", ".", "..") for p in parts[:-1]) or parts[-1] in (".", ".."):
        raise Refused(WRONG_FILES)
    return ("/".join(parts[:-1]), parts[-1])


def _limit_for(name: str) -> int:
    if name.endswith(".onnx"):
        return MAX_MODEL_BYTES
    if name.endswith(".onnx.json"):
        return MAX_CONFIG_BYTES
    return MAX_SUMS_BYTES if name == "SHA256SUMS" else MAX_DOC_BYTES


def _read_members(data: bytes) -> dict[str, bytes]:
    if len(data) > MAX_ZIP_BYTES:
        raise Refused(TOO_BIG, 413)
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
        infos = zf.infolist()
    except Exception as e:  # noqa: BLE001 - zipfile raises many kinds on junk
        raise Refused(NOT_A_ZIP) from e
    with zf:
        if len(infos) > MAX_ENTRIES:
            raise Refused(WRONG_FILES)
        wanted: dict[str, zipfile.ZipInfo] = {}
        folders: set[str] = set()
        dir_entries: list[str] = []
        for info in infos:
            folder, name = _entry_parts(info)
            if not name:                     # a folder entry, "word/"
                dir_entries.append(folder)
                continue
            folders.add(folder)
            if name in wanted:
                raise Refused(WRONG_FILES)
            wanted[name] = info
        if len(folders) != 1 or any(d not in folders for d in dir_entries):
            raise Refused(WRONG_FILES)
        models = [n for n in wanted if n.endswith(".onnx")]
        if len(models) != 1 or not _STEM_RE.match(models[0][:-5]):
            raise Refused(WRONG_FILES)
        stem = models[0][:-5]
        required = {f"{stem}.onnx", "SHA256SUMS", *DOCS}
        if not required <= set(wanted) or set(wanted) - required - {f"{stem}.onnx.json"}:
            raise Refused(WRONG_FILES)
        out: dict[str, bytes] = {}
        for name, info in wanted.items():
            if info.flag_bits & 1 or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise Refused(WRONG_FILES)
            limit = _limit_for(name)
            if info.file_size > limit:
                raise Refused(TOO_BIG, 413)
            try:
                with zf.open(info) as f:
                    blob = f.read(limit + 1)
            except Exception as e:  # noqa: BLE001 - bad CRC, bad deflate, truncation
                raise Refused(DAMAGED) from e
            if len(blob) > limit:
                raise Refused(TOO_BIG, 413)
            out[name] = blob
        return out


def _check_sums(files: dict[str, bytes]) -> None:
    listed: dict[str, str] = {}
    try:
        lines = files["SHA256SUMS"].decode("ascii").splitlines()
    except UnicodeDecodeError as e:
        raise Refused(CHANGED) from e
    for line in lines:
        if not line.strip():
            continue
        m = _SUMS_RE.match(line.rstrip())
        if m is None or m.group(2) in listed:
            raise Refused(CHANGED)
        listed[m.group(2)] = m.group(1)
    if set(listed) != set(files) - {"SHA256SUMS"}:
        raise Refused(CHANGED)
    for name, digest in listed.items():
        if hashlib.sha256(files[name]).hexdigest() != digest:
            raise Refused(CHANGED)


def _text(blob: bytes) -> str:
    try:
        out = blob.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise Refused(WRONG_FILES) from e
    if "\x00" in out:
        raise Refused(WRONG_FILES)
    return out


def read_bundle(data: bytes) -> Bundle:
    """Blocking. The zip's five files, checked. Raises :class:`Refused`.
    The model is checked by :func:`check_model` here too, not yet run."""
    files = _read_members(data)
    _check_sums(files)
    model_name = next(n for n in files if n.endswith(".onnx"))
    stem = model_name[:-5]
    config = files.get(f"{stem}.onnx.json")
    if config is not None:
        try:
            if not isinstance(json.loads(config.decode("utf-8")), dict):
                raise ValueError("not an object")
        except (ValueError, UnicodeDecodeError, RecursionError) as e:
            raise Refused(WRONG_FILES) from e
    model = files[model_name]
    check_model(model)
    return Bundle(stem=stem, model=model, config=config,
                  card=_text(files["MODEL_CARD.md"]), notice=_text(files["LICENSE-NOTICE.md"]),
                  sha256=hashlib.sha256(model).hexdigest())


# ── the model's structure ────────────────────────────────────────────────
# Protobuf wire format, read by hand: (field number, wire type, value). The
# field numbers are onnx.proto's. Every occurrence of a field is checked, so
# a repeated or merged field hides nothing, and an unknown one is refused.

_VARINT, _I64, _LEN, _I32 = 0, 1, 2, 5


def _varint(buf: memoryview, pos: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        if pos >= len(buf) or shift > 63:
            raise Refused(NOT_PLAIN)
        byte = buf[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, pos
        shift += 7


class _Walk:
    def __init__(self) -> None:
        self.fields = 0

    def __call__(self, buf: memoryview, allowed: dict[int, tuple[int, ...]]):
        pos = 0
        while pos < len(buf):
            self.fields += 1
            if self.fields > _MAX_FIELDS:
                raise Refused(NOT_PLAIN)
            key, pos = _varint(buf, pos)
            field, wire = key >> 3, key & 7
            if wire not in allowed.get(field, ()):
                raise Refused(NOT_PLAIN)
            if wire == _VARINT:
                value, pos = _varint(buf, pos)
            else:
                if wire == _LEN:
                    size, pos = _varint(buf, pos)
                else:
                    size = 8 if wire == _I64 else 4
                if size > len(buf) - pos:
                    raise Refused(NOT_PLAIN)
                value, pos = buf[pos:pos + size], pos + size
            yield field, wire, value


def _str(value: memoryview) -> str:
    try:
        return bytes(value).decode("utf-8")
    except UnicodeDecodeError as e:
        raise Refused(NOT_PLAIN) from e


_L, _V = (_LEN,), (_VARINT,)
_MODEL_FIELDS = {1: _V, 2: _L, 3: _L, 4: _L, 5: _V, 6: _L, 7: _L, 8: _L, 14: _L}
# 20 (training_info) and 25 (functions) are left out: both are refused.
_OPSET_FIELDS = {1: _L, 2: _V}
_GRAPH_FIELDS = {1: _L, 2: _L, 5: _L, 10: _L, 11: _L, 12: _L, 13: _L, 16: _L}
_NODE_FIELDS = {1: _L, 2: _L, 3: _L, 4: _L, 5: _L, 6: _L, 7: _L, 9: _L}
# No graphs (6, 11), sparse tensors (22, 23), tensor lists (10) or
# references (21): a tensor attribute (5) is the only nested value.
_ATTR_FIELDS = {1: _L, 2: (_I32,), 3: _V, 4: _L, 5: _L, 7: (_I32, _LEN),
                8: (_VARINT, _LEN), 9: _L, 13: _L, 20: _V}
# 13 (external_data) is named here only to say why it is refused.
_TENSOR_FIELDS = {1: (_VARINT, _LEN), 2: _V, 4: (_I32, _LEN), 5: (_VARINT, _LEN),
                  7: (_VARINT, _LEN), 8: _L, 9: _L, 10: (_I64, _LEN),
                  11: (_VARINT, _LEN), 12: _L, 13: _L, 14: _V, 16: _L}


def _ints(value, wire: int) -> list[int]:
    """One occurrence of a repeated int64 field, packed or not, signed."""
    if wire == _VARINT:
        raw = [value]
    else:
        raw, pos = [], 0
        while pos < len(value):
            n, pos = _varint(value, pos)
            raw.append(n)
    return [n - (1 << 64) if n >= 1 << 63 else n for n in raw]


def _size(shape: list[int]) -> int:
    """Elements of a tensor; refused when a dimension or the whole is too big."""
    total = 1
    for dim in shape:
        if not 0 <= dim <= _MAX_TENSOR_ELEMENTS:
            raise Refused(NOT_PLAIN)
        total *= dim
        if total > _MAX_TENSOR_ELEMENTS:
            raise Refused(TOO_HEAVY)
    if len(shape) > 8:
        raise Refused(NOT_PLAIN)
    return total


def _check_tensor(walk: _Walk, buf: memoryview) -> tuple[str, list[int]]:
    """``(name, shape)`` of a weight kept inside the file."""
    name, shape = "", []
    for field, wire, value in walk(buf, _TENSOR_FIELDS):
        if field == 13 or (field == 14 and value != 0):
            raise Refused(EXTERNAL)
        if field == 2 and value not in _TENSOR_TYPES:
            raise Refused(NOT_PLAIN)
        if field == 1:
            shape += _ints(value, wire)
        elif field == 8:
            name = _str(value)
    _size(shape)
    return name, shape


# ValueInfoProto → TypeProto → TypeProto.Tensor → TensorShapeProto → Dimension
_VALUE_FIELDS = {1: _L, 2: _L, 3: _L, 4: _L}
_TYPE_FIELDS = {1: _L, 6: _L}
_TENSOR_TYPE_FIELDS = {1: _V, 2: _L}
_SHAPE_FIELDS = {1: _L}
_DIM_FIELDS = {1: _V, 2: _L, 3: _L}


def _input_shape(walk: _Walk, buf: memoryview) -> tuple[str, list[int]]:
    """``(name, shape)`` of a graph input; a named (batch) dimension is 1."""
    name, shape = "", []
    for field, _, value in walk(buf, _VALUE_FIELDS):
        if field == 1:
            name = _str(value)
        elif field == 2:
            for f, _, tensor_type in walk(value, _TYPE_FIELDS):
                if f != 1:
                    raise Refused(NOT_PLAIN)
                for f2, _, dims in walk(tensor_type, _TENSOR_TYPE_FIELDS):
                    if f2 != 2:
                        continue
                    for _, _, dim in walk(dims, _SHAPE_FIELDS):
                        size = 1
                        for f3, _, v in walk(dim, _DIM_FIELDS):
                            if f3 == 1:
                                size = v
                        shape.append(size)
    return name, shape


@dataclass
class _Node:
    op: str
    inputs: list[str]
    outputs: list[str]
    ints: dict[str, list[int]]       # integer attributes by name
    value: list[int] | None          # a Constant's shape


def _read_node(walk: _Walk, buf: memoryview) -> _Node:
    op = None
    node = _Node("", [], [], {}, None)
    for field, _, value in walk(buf, _NODE_FIELDS):
        if field == 1:
            node.inputs.append(_str(value))
        elif field == 2:
            node.outputs.append(_str(value))
        elif field == 4:
            op = _str(value)
            if op not in ALLOWED_OPS:
                raise Refused(CUSTOM)
        elif field == 7 and _str(value) not in _ONNX_DOMAINS:
            raise Refused(CUSTOM)
        elif field == 5:
            name, ints, tensors = "", [], []
            for f, wire, v in walk(value, _ATTR_FIELDS):
                if f == 1:
                    name = _str(v)
                elif f == 3:
                    ints = _ints(v, wire)
                elif f == 8:
                    ints += _ints(v, wire)
                elif f == 5:
                    tensors.append(_check_tensor(walk, v)[1])
            if len(tensors) > 1 or name in node.ints:
                raise Refused(NOT_PLAIN)
            node.ints[name] = ints
            if name == "value" and tensors:
                node.value = tensors[0]
    if op is None or not node.outputs:
        raise Refused(NOT_PLAIN)
    node.op = op
    return node


def _broadcast(a: list[int], b: list[int]) -> list[int]:
    rank = max(len(a), len(b))
    a, b = [1] * (rank - len(a)) + a, [1] * (rank - len(b)) + b
    out = []
    for x, y in zip(a, b):
        if x != y and 1 not in (x, y):
            raise Refused(NOT_PLAIN)
        out.append(y if x == 1 else x)
    return out


def _output_shape(node: _Node, shapes: list[list[int]]) -> tuple[list[int], int]:
    """``(shape, multiply-adds)`` of a node from its inputs' shapes. A node
    this can't work out is refused."""
    op = node.op
    attr = {k: v[0] for k, v in node.ints.items() if v}
    if op == "Constant":
        if node.value is not None:
            return node.value, 0
        for name in ("value_float", "value_int"):
            if name in node.ints:
                return [], 0
        for name in ("value_floats", "value_ints"):
            if name in node.ints:
                return [_MAX_OUTPUT_ELEMENTS], 0     # not written by the trainer
        raise Refused(NOT_PLAIN)
    if not shapes:
        raise Refused(NOT_PLAIN)
    first = shapes[0]
    if op in ("Relu", "Sigmoid", "Sqrt", "Identity", "LayerNormalization"):
        out = first
        for other in shapes[1:]:
            _broadcast(first, other)
        return out, 0
    if op in ("Add", "Sub", "Mul", "Div", "Pow") and len(shapes) == 2:
        return _broadcast(first, shapes[1]), 0
    if op == "Flatten":
        axis = attr.get("axis", 1)
        axis += len(first) if axis < 0 else 0
        if not 0 <= axis <= len(first):
            raise Refused(NOT_PLAIN)
        return [_size(first[:axis]), _size(first[axis:])], 0
    if op == "ReduceMean":
        rank = len(first)
        axes = [a + rank if a < 0 else a for a in node.ints.get("axes", range(rank))]
        if any(not 0 <= a < rank for a in axes):
            raise Refused(NOT_PLAIN)
        keep = attr.get("keepdims", 1)
        return [1 if i in axes else d for i, d in enumerate(first) if keep or i not in axes], 0
    if op == "Gemm" and len(shapes) in (2, 3) and len(first) == 2 and len(shapes[1]) == 2:
        rows, inner = first[::-1] if attr.get("transA", 0) else first
        inner_b, cols = shapes[1][::-1] if attr.get("transB", 0) else shapes[1]
        if inner != inner_b:
            raise Refused(NOT_PLAIN)
        if len(shapes) == 3 and _broadcast([rows, cols], shapes[2]) != [rows, cols]:
            raise Refused(NOT_PLAIN)
        return [rows, cols], rows * cols * inner
    if op == "MatMul" and len(shapes) == 2 and first and shapes[1]:
        a, b = first, shapes[1]
        left = [1, *a] if len(a) == 1 else a
        right = [*b, 1] if len(b) == 1 else b
        if left[-1] != right[-2]:
            raise Refused(NOT_PLAIN)
        out = _broadcast(left[:-2], right[:-2])
        out += [left[-2]] if len(a) > 1 else []
        out += [right[-1]] if len(b) > 1 else []
        return out, _size(out) * left[-1]
    raise Refused(NOT_PLAIN)


def _check_cost(nodes: list[_Node], shapes: dict[str, list[int]]) -> None:
    """Work every node's output size out from the input and the weights, in
    order, and refuse a model that asks a room for more than a wake word."""
    cost = 0
    for node in nodes:
        known = []
        for name in node.inputs:
            if name:
                if name not in shapes:
                    raise Refused(NOT_PLAIN)
                known.append(shapes[name])
        out, work = _output_shape(node, known)
        size = _size(out)
        cost += work + size * len(node.outputs)
        if size > _MAX_OUTPUT_ELEMENTS or cost > _MAX_COST:
            raise Refused(TOO_HEAVY)
        for name in node.outputs:
            if name:
                if name in shapes:       # one name, one value
                    raise Refused(NOT_PLAIN)
                shapes[name] = out


def check_model(data: bytes) -> None:
    """Blocking. Raise :class:`Refused` unless ``data`` is an ONNX model
    made only of :data:`ALLOWED_OPS`, with every weight inside the file, that
    asks no more of a device than a wake word does."""
    if len(data) > MAX_MODEL_BYTES:
        raise Refused(TOO_BIG, 413)
    walk = _Walk()
    graphs = opsets = 0
    nodes: list[_Node] = []
    weights: dict[str, list[int]] = {}
    inputs: list[tuple[str, list[int]]] = []
    for field, _, value in walk(memoryview(data), _MODEL_FIELDS):
        if field == 8:
            domain, version = "", 0
            for f, _, v in walk(value, _OPSET_FIELDS):
                if f == 1:
                    domain = _str(v)
                    if domain not in _ONNX_DOMAINS:
                        raise Refused(CUSTOM)
                else:
                    version = v
            if not 1 <= version <= MAX_OPSET:
                raise Refused(NOT_PLAIN)
            opsets += 1
        elif field == 7:
            graphs += 1
            for f, _, v in walk(value, _GRAPH_FIELDS):
                if f == 5:
                    name, shape = _check_tensor(walk, v)
                    if not name or name in weights:
                        raise Refused(NOT_PLAIN)
                    weights[name] = shape
                elif f == 11:
                    inputs.append(_input_shape(walk, v))
                elif f == 1:
                    if len(nodes) >= _MAX_NODES:
                        raise Refused(NOT_PLAIN)
                    nodes.append(_read_node(walk, v))
    fed = [(n, s) for n, s in inputs if n not in weights]
    if graphs != 1 or not opsets or not nodes or len(fed) != 1:
        raise Refused(NOT_PLAIN)
    name, shape = fed[0]
    if len(shape) != 3 or shape[0] != 1 or not 1 <= shape[1] <= 256 or shape[2] != 96:
        raise Refused(WONT_RUN)
    _check_cost(nodes, {**weights, name: shape})


# ── running it once ──────────────────────────────────────────────────────

PROBE_TIMEOUT_SEC = 30.0
# Exit codes: 0 runs as a wake word model, 3 it doesn't; anything else (no
# onnxruntime, out of memory, a crash) is "couldn't check".
_PROBE = r"""
import sys
try:
    import resource
    resource.setrlimit(resource.RLIMIT_DATA, (2 << 30, 2 << 30))
except Exception:
    pass
import numpy as np
import onnxruntime as ort
data = sys.stdin.buffer.read()
try:
    so = ort.SessionOptions()
    so.intra_op_num_threads = so.inter_op_num_threads = 1
    so.log_severity_level = 4
    so.add_session_config_entry("session.load_model_format", "ONNX")    # as the rooms read it
    s = ort.InferenceSession(data, so, providers=["CPUExecutionProvider"])
    i, o = s.get_inputs(), s.get_outputs()
    shape = i[0].shape
    assert len(i) == 1 and len(o) == 1 and i[0].type == "tensor(float)"
    assert len(shape) == 3 and shape[2] == 96 and isinstance(shape[1], int) and 1 <= shape[1] <= 256
    y = s.run(None, {i[0].name: np.zeros((1, shape[1], 96), np.float32)})[0]
    assert y.shape == (1, 1) and np.isfinite(y).all() and 0.0 <= float(y[0, 0]) <= 1.0
except MemoryError:
    sys.exit(4)
except Exception:
    sys.exit(3)
"""
_PROBE_LOCK = threading.Lock()     # one at a time


def probe_model(model: bytes) -> None:
    """Blocking. Load and run the model once, in its own process, so a file
    that crashes, hangs or eats memory does so there."""
    with _PROBE_LOCK:
        try:
            done = subprocess.run(
                [sys.executable, "-I", "-c", _PROBE], input=model,
                capture_output=True, timeout=PROBE_TIMEOUT_SEC,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (subprocess.TimeoutExpired, OSError) as e:
            raise Refused(CANT_CHECK) from e
    if done.returncode == 3:
        raise Refused(WONT_RUN)
    if done.returncode != 0:
        raise Refused(CANT_CHECK)


# ── what the card suggests ───────────────────────────────────────────────

def suggested_phrase(bundle: Bundle) -> str:
    """The card's phrase when it is one Domovoi takes, else the model's
    name in words. A suggestion only: the person can change it."""
    from domovoi.models import MAX_WAKE_PHRASE_CHARS, WAKE_PHRASE_PATTERN

    m = re.search(r"^\| Phrase \| (.{1,400}?) \|\s*$", bundle.card, re.M)
    for candidate in ((m.group(1).replace("\\", "") if m else ""),
                      bundle.stem.replace("_", " ")):
        candidate = candidate.strip()
        if 0 < len(candidate) <= MAX_WAKE_PHRASE_CHARS and re.match(WAKE_PHRASE_PATTERN, candidate):
            return candidate
    return ""


def suggested_threshold(bundle: Bundle) -> float:
    m = re.search(r"^\| Recommended threshold \| ([0-9.]{1,8})[ |]", bundle.card, re.M)
    try:
        value = float(m.group(1)) if m else 0.7
    except ValueError:
        value = 0.7
    return value if math.isfinite(value) and 0.0 < value <= 1.0 else 0.7
