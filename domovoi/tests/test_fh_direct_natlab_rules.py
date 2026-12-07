"""The NAT lab's own judging (scripts/dev/fh_direct_natlab/natlab.py), no
namespaces needed: a failure row passes only on the helper's real "no
packets" result, never on a timeout or an error event; the forward rows
need the forward address on offer and the NAT labels; and the
both_strict-or-no_packets decision is core's own (direct_service). The
lab itself runs as root in CI's fh-natlab job."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from domovoi.friend_houses import direct as dr
from domovoi.friend_houses import direct_service as ds
from domovoi.friend_houses import direct_wire as dw

LAB = Path(__file__).resolve().parents[2] / "scripts" / "dev" / "fh_direct_natlab" / "natlab.py"


def _lab():
    spec = importlib.util.spec_from_file_location("fh_natlab_under_test", LAB)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # its dataclasses look their module up
    spec.loader.exec_module(mod)
    return mod


def _row(lab, row_id):
    (row,) = [r for r in lab.ROWS if r.id == row_id]
    return row


def test_only_the_helpers_no_packets_counts_as_a_failed_step() -> None:
    lab = _lab()
    assert lab.step_answer_problem("a", "punch", {"ev": "step", "ok": False, "reason": "no_packets"}) is None
    assert lab.step_answer_problem("a", "punch", {"ev": "step", "ok": True, "remote_kind": "stun"}) is None
    for bad in ({"ev": "lab_no_answer", "op": "attempt"},           # the lab's own timeout
                {"ev": "failed", "reason": "no_packets"},           # an order the helper threw on
                {"ev": "failed", "reason": "helper_down"},
                {"ev": "step", "ok": False, "reason": "cancelled"}):
        assert lab.step_answer_problem("b", "dial", bad), bad


def test_the_forward_rows_need_the_labels_and_the_forward_on_offer() -> None:
    lab = _lab()
    for row_id in ("cgn_own_forward", "two_routers_inner_only"):
        row = _row(lab, row_id)
        assert row.expect["nat_a"] == "keeps_port" and row.expect["nat_b"] == "changes_port"
        ok = {"outcome": "failed", "reason": "no_packets", "nat_a": "keeps_port", "nat_b": "changes_port",
              "offer_kinds": ["forward", "lan", "stun"], "answer_kinds": ["lan", "stun"]}
        assert lab.compare(row, ok) == []
        assert lab.compare(row, {**ok, "offer_kinds": ["lan", "stun"]})       # no forward offered
        assert lab.compare(row, {**ok, "nat_a": "udp_blocked"})               # the wrong reason for failing
        assert lab.compare(row, {"outcome": "helper_error", "error": "house a, dial: lab_no_answer"})


def test_the_give_up_reason_is_cores() -> None:
    def peer(label):
        return dw.Status(0, dw.Router.UNKNOWN, ds.nat_code(label), dr.HELPER_VERSION)

    assert ds.give_up_reason(peer("changes_port"), {"nat": "changes_port"}) is dw.Reason.BOTH_STRICT
    assert ds.give_up_reason(peer("keeps_port"), {"nat": "changes_port"}) is dw.Reason.NO_PACKETS
    assert ds.give_up_reason(peer("changes_port"), {"nat": "keeps_port"}) is dw.Reason.NO_PACKETS
    assert ds.give_up_reason(None, {"nat": "changes_port"}) is dw.Reason.NO_PACKETS
    assert ds.nat_code("nonsense") is dw.Nat.UNKNOWN and ds.nat_code(None) is dw.Nat.UNKNOWN
    src = LAB.read_text(encoding="utf-8")
    assert "ds.give_up_reason(" in src and '== "changes_port" and' not in src   # not re-derived in the lab


def test_every_bridge_has_a_fixed_mac_and_labels_say_why() -> None:
    # CI run 47931251355: a bridge without its own MAC follows its ports',
    # so routers built earlier sent STUN to a MAC the gateway had dropped.
    lab = _lab()
    cmds: list[tuple[str, ...]] = []
    rec = lab.Lab(log=lambda line: None)
    rec.sh = lambda *args, check=True: cmds.append(args)
    rec.bridge("nlab-inet")
    (add,) = [c for c in cmds if "add" in c]
    mac = add[add.index("address") + 1]
    assert mac == lab.bridge_mac("nlab-inet") and int(mac.split(":")[0], 16) & 0b11 == 0b10  # local, unicast
    assert lab.bridge_mac("nlab-3a-r") != mac
    why = lab.stun_why({"stun": [{"name": "s1", "ok": True, "sent": True, "ms": 12},
                                 {"name": "s2", "ok": False, "sent": True, "ms": 8000},
                                 {"name": "s3", "ok": False, "sent": False, "ms": 0}]})
    assert why == "s1 answered in 12 ms; s2: no answer within 8000 ms; s3: no lookup sent"
