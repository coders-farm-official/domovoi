"""scripts/dev/osv_submodules.py: gitlinks -> OSV-Scanner custom lockfile.

Pure parsing, no git, no network, no DB.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("osv_submodules", REPO / "scripts/dev/osv_submodules.py")
osv_submodules = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(osv_submodules)

D = "native/domovoi-calls/third_party"
LS_TREE = (
    f"160000 commit 79a59b7a0ace344ccf02e82e8609c88974e76a3b\t{D}/libsodium\n"
    f"160000 commit ddbe48383984d56acd9e1ab6a090c54ca6b735a6\t{D}/opus\n"
    f"100644 blob 0123456789012345678901234567890123456789\t{D}/README.md\n"
)
CONFIG = (
    "submodule.android/native/sherpa-onnx/src.path android/native/sherpa-onnx/src\n"
    "submodule.android/native/sherpa-onnx/src.url https://github.com/k2-fsa/sherpa-onnx\n"
    f"submodule.{D}/libsodium.path {D}/libsodium\n"
    f"submodule.{D}/libsodium.url https://github.com/jedisct1/libsodium\n"
    f"submodule.{D}/opus.path {D}/opus\n"
    f"submodule.{D}/opus.url https://github.com/xiph/opus.git\n"
)


def test_only_the_folder_s_submodules_by_commit_in_the_documented_shape():
    doc = osv_submodules.lockfile(D, LS_TREE, CONFIG)
    assert doc == {"results": [{"packages": [
        {"package": {"name": "github.com/jedisct1/libsodium",
                     "commit": "79a59b7a0ace344ccf02e82e8609c88974e76a3b"}},
        {"package": {"name": "github.com/xiph/opus",
                     "commit": "ddbe48383984d56acd9e1ab6a090c54ca6b735a6"}},
    ]}]}


def test_a_folder_with_no_submodule_fails_rather_than_scanning_nothing():
    with pytest.raises(SystemExit, match="nothing to scan"):
        osv_submodules.lockfile(D, f"100644 blob {'0' * 40}\t{D}/README.md\n", CONFIG)


def test_a_submodule_without_a_url_fails():
    extra = LS_TREE + f"160000 commit {'a' * 40}\t{D}/libuv\n"
    with pytest.raises(SystemExit, match="libuv"):
        osv_submodules.lockfile(D, extra, CONFIG)
