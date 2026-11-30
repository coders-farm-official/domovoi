"""The cover check's split (lost / never / can't tell) and the one-off
names repair (``domovoi/cover_art_names.py``): append-only, strict walk or
skip, verify and roll back, Undo per file and per run, the plan the
confirmation shows, the paced job and its routes.

Example names only (alex / sam); every file is built in ``tmp_path``.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from domovoi import cover_art_check as cc
from domovoi import cover_art_names as cn
from domovoi import cover_art_writer as cw
from domovoi import media_tags
from domovoi.config import settings
from domovoi.tests import media_writer as mw
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_cover_art_tag_safety import (
    NEW,
    apic,
    frame,
    frames_of,
    mp3,
    run,
    txt,
)


def names_of(path: Path) -> tuple[str | None, str | None, str | None]:
    return cw._names(media_tags.read(path))


def stripped(path: Path, *, version: int = 3) -> Path:
    """What the old writer left: its cover, and the artist frame only."""
    return mp3(path, [frame(b"APIC", apic(NEW), version=version),
                      frame(b"TPE1", txt("alex"), version=version)], version=version)


def snap_for(tmp_path: Path, track_id: int, p: Path) -> Path:
    return cn.names_snapshot_path(track_id, str(p), tmp_path / "originals")


# ─── 1. The split: lost / never / can't tell ─────────────────────────────


def _row(p: Path, **kw) -> cc.Row:
    base = {"track_id": 1, "file_path": str(p), "title": "Song", "artist": "alex", "album": "Live",
            "state": "written", "snapshot_path": None}
    base.update(kw)
    return cc.Row(**base)


@pytest.mark.parametrize(("kw", "name", "want"), [
    ({}, "album", ("lost", "read_from_tag")),
    ({}, "title", ("lost", "not_file_name")),
    ({"title": "Track 01"}, "title", ("unknown", "file_name")),
    ({"enrich_outcome": "matched"}, "title", ("unknown", "renamed")),
    ({"enrich_outcome": "manual"}, "album", ("unknown", "renamed")),
    ({"enrich_outcome": "no_match"}, "title", ("lost", "not_file_name")),
    ({"source": "someplugin"}, "title", ("unknown", "plugin")),
    ({"added_via": "voice"}, "album", ("unknown", "plugin")),
    ({"year": "1999"}, "year", ("lost", "read_from_tag")),
    ({"enrich_outcome": "disagreed"}, "title", ("unknown", "renamed")),
    ({"enrich_outcome": "recheck"}, "album", ("unknown", "renamed")),
    ({"tag_changes": True}, "title", ("unknown", "renamed")),
    ({"tag_changes": True}, "album", ("unknown", "renamed")),
    ({"has_mbid": True}, "album", ("unknown", "musicbrainz")),
    ({"has_mbid": True}, "title", ("lost", "not_file_name")),
])
def test_provenance_from_the_library_row(tmp_path, kw, name, want) -> None:
    p = tmp_path / "alex - Track_01 (Official Video).mp3"
    row = _row(p, **kw)
    assert cc.provenance(row, name, p, readable=True, original=None, created_tag=False) == want


def test_provenance_proof_beats_the_row(tmp_path) -> None:
    p = tmp_path / "x.mp3"
    row = _row(p, enrich_outcome="matched")
    # A kept original tag decides, either way.
    assert cc.provenance(row, "title", p, readable=True, original={"title"}, created_tag=False) \
        == ("lost", "original_tag")
    assert cc.provenance(row, "title", p, readable=True, original=set(), created_tag=False) \
        == ("never", "original_tag")
    # A file that had no tag before Domovoi's first write never had a name in it.
    assert cc.provenance(row, "album", p, readable=True, original=None, created_tag=True) \
        == ("never", "no_tag")
    # A tag that doesn't read now: no claim at all.
    assert cc.provenance(row, "title", p, readable=False, original=None, created_tag=True) \
        == ("unknown", "unreadable")


def test_the_check_splits_and_sorts_by_group_then_folder(tmp_path, monkeypatch) -> None:
    music = tmp_path / "music"
    orig = tmp_path / "originals"
    orig.mkdir()
    # Lost: the title isn't in the file name, and recognition never renamed it.
    lost = stripped(music / "B" / "track1.mp3")
    # Never: the snapshot says the file had no tag before Domovoi's write.
    never = stripped(music / "A" / "never.mp3")
    never_snap = orig / "2-0000000000000000.json"
    never_snap.write_text(json.dumps({"format": "id3", "created_tag": True, "frames": []}))
    # Can't tell: the title is the file name, so either could have given it.
    unknown = stripped(music / "sam - Morning.mp3")
    rows = [
        _row(lost, track_id=1, album=None),
        _row(never, track_id=2, album=None, snapshot_path=str(never_snap)),
        _row(unknown, track_id=3, title="Morning", album=None),
    ]
    doc = cc.check(rows, music_root=music.resolve())
    assert doc["groups"] == {"lost": 1, "never": 1, "unknown": 1}
    assert [it["group"] for it in doc["items"]] == ["lost", "never", "unknown"]
    got = {it["track_id"]: it for it in doc["items"]}
    assert got[1]["names"] == {"title": {"group": "lost", "reason": "not_file_name"}}
    assert got[2]["names"]["title"] == {"group": "never", "reason": "no_tag"}
    assert got[3]["names"]["title"] == {"group": "unknown", "reason": "file_name"}
    assert doc["kept"] == {"original_tag": 0, "pictures": 1, "none": 2}
    assert doc["group_folders"] == [
        {"group": "lost", "folder": "B", "count": 1}, {"group": "never", "folder": "A", "count": 1},
        {"group": "unknown", "folder": ".", "count": 1}]
    assert doc["reasons"] == {"lost:not_file_name": 1, "never:no_tag": 1, "unknown:file_name": 1}


def test_a_kept_original_tag_tells_lost_from_never(tmp_path) -> None:
    p = mp3(tmp_path / "music" / "a.mp3", [frame(b"TIT2", txt("Song")), frame(b"TPE1", txt("alex"))])
    snap = tmp_path / "originals" / "1-0123456789abcdef.json"
    cw.write_front_cover(p, NEW, snapshot_path=snap)
    # Something later drops the title; the album was never in the tag.
    parsed = cw._parse(p, "id3")
    audio = p.read_bytes()[parsed.head_len:]
    p.write_bytes(cw._id3_bytes(parsed, [f for f in parsed.frames if f.fid != "TIT2"]) + audio)
    doc = cc.check([_row(p, snapshot_path=str(snap), enrich_outcome="matched")])
    it = doc["items"][0]
    assert it["names"] == {"title": {"group": "lost", "reason": "original_tag"},
                           "album": {"group": "never", "reason": "original_tag"}}
    assert it["group"] == "lost" and it["lost_frames"] == ["TIT2"] and it["original_tag"] is True


def test_truncation_keeps_whole_groups_in_order(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(cc, "MAX_ITEMS", 2)
    music = tmp_path / "music"
    rows = [_row(stripped(music / f / f"{i}.mp3"), track_id=i, album=None)
            for i, f in enumerate(["C", "A", "B"], start=1)]
    doc = cc.check(rows, music_root=music.resolve())
    assert doc["truncated"] is True and doc["suspects"] == 3
    assert [it["folder"] for it in doc["items"]] == ["A", "B"]
    assert {f["folder"]: f["count"] for f in doc["folders"]} == {"A": 1, "B": 1, "C": 1}


# ─── 2. Writing names: append-only, verified ─────────────────────────────


@pytest.mark.parametrize("version", [3, 4])
def test_missing_names_are_appended_and_every_frame_kept(tmp_path, version) -> None:
    p = stripped(tmp_path / "a.mp3", version=version)
    before = frames_of(p)
    audio = p.read_bytes()[cw._parse(p, "id3").head_len:]
    snap = snap_for(tmp_path, 1, p)
    res = cn.put_names(p, {"title": "Café Song", "album": "Live at sam’s", "artist": "other"},
                       snapshot_path=snap, run_id="r" * 32, track_id=1)
    assert res.fields == ["title", "album"]          # the artist frame is there: left alone
    after = frames_of(p)
    assert after[:len(before)] == before             # every frame, bytes and order
    assert [f[0] for f in after[len(before):]] == ["TIT2", "TALB"]
    assert after[-2][2][0] == (3 if version == 4 else 1)
    assert names_of(p) == ("Café Song", "alex", "Live at sam’s")
    assert p.read_bytes()[cw._parse(p, "id3").head_len:] == audio
    data = json.loads(snap.read_text())
    assert data["fields"] == ["title", "album"] and "pending" not in data
    assert data["written_tag_sha256"] == cw._sha(cw._parse(p, "id3").raw)


def test_an_existing_frame_is_never_replaced(tmp_path) -> None:
    # An empty title frame, an album artist with text: neither is touched,
    # and there is nothing left to add.
    p = mp3(tmp_path / "a.mp3", [frame(b"TIT2", b"\x03"), frame(b"TPE2", txt("sam"))])
    before = p.read_bytes()
    with pytest.raises(cw.CoverWriteSkipped, match="has these names already"):
        cn.put_names(p, {"title": "Song", "artist": "alex"}, snapshot_path=snap_for(tmp_path, 1, p),
                     run_id="r" * 32, track_id=1)
    assert p.read_bytes() == before
    assert not snap_for(tmp_path, 1, p).exists()


@pytest.mark.parametrize("bad", ["", "   ", "a\x00b", "line\nbreak", "x" * (cn.MAX_TEXT + 1), None, 5])
def test_a_name_that_cannot_be_written_cleanly_is_not(bad) -> None:
    assert cn.clean_value(bad) is None


@pytest.mark.parametrize("odd", [b"TCP\x00", b"COM "])
def test_a_tag_the_strict_walk_cannot_read_is_skipped_byte_identical(tmp_path, odd) -> None:
    p = mp3(tmp_path / "a.mp3", [frame(b"TPE1", txt("alex")), odd + b"\x00\x00\x00\x02\x00\x00ab",
                                 frame(b"TALB", txt("x"))])
    before = p.read_bytes()
    with pytest.raises(cw.CoverWriteSkipped, match="damaged"):
        cn.put_names(p, {"title": "Song"}, snapshot_path=snap_for(tmp_path, 1, p),
                     run_id="r" * 32, track_id=1)
    assert p.read_bytes() == before and not snap_for(tmp_path, 1, p).exists()


def test_a_copy_whose_names_read_wrong_never_replaces_the_file(tmp_path, monkeypatch) -> None:
    p = stripped(tmp_path / "a.mp3")
    before = p.read_bytes()
    real = cw._names
    calls = []

    def copy_differs(f):                  # before | copy | in place
        calls.append(f)
        got = real(f)
        return got if len(calls) != 2 else (None, got[1], got[2])

    monkeypatch.setattr(cw, "_names", copy_differs)
    with pytest.raises(cw.CoverWriteSkipped, match="names read differently"):
        cn.put_names(p, {"title": "Song"}, snapshot_path=snap_for(tmp_path, 1, p),
                     run_id="r" * 32, track_id=1)
    assert p.read_bytes() == before and not snap_for(tmp_path, 1, p).exists()


def test_a_difference_in_place_rolls_the_file_back(tmp_path, monkeypatch) -> None:
    p = stripped(tmp_path / "a.mp3")
    before = p.read_bytes()
    real = cw._names
    calls = []

    def in_place_differs(f):
        calls.append(f)
        got = real(f)
        return got if len(calls) != 3 else ("other", got[1], got[2])

    monkeypatch.setattr(cw, "_names", in_place_differs)
    with pytest.raises(cw.CoverWriteSkipped, match="original tag was put back"):
        cn.put_names(p, {"title": "Song"}, snapshot_path=snap_for(tmp_path, 1, p),
                     run_id="r" * 32, track_id=1)
    assert p.read_bytes() == before and not snap_for(tmp_path, 1, p).exists()


def test_a_second_repair_waits_for_the_first_to_be_undone(tmp_path) -> None:
    p = stripped(tmp_path / "a.mp3")
    snap = snap_for(tmp_path, 1, p)
    cn.put_names(p, {"title": "Song"}, snapshot_path=snap, run_id="a" * 32, track_id=1)
    with pytest.raises(cw.CoverWriteSkipped, match="undo that first"):
        cn.put_names(p, {"album": "Live"}, snapshot_path=snap, run_id="b" * 32, track_id=1)


# ─── 3. Undo ─────────────────────────────────────────────────────────────


def test_undo_puts_the_exact_bytes_back(tmp_path) -> None:
    p = stripped(tmp_path / "a.mp3", version=4)
    before = p.read_bytes()
    snap = snap_for(tmp_path, 1, p)
    cn.put_names(p, {"title": "Song", "album": "Live"}, snapshot_path=snap, run_id="r" * 32, track_id=1)
    assert cn.undo_names(p, snap) == ["title", "album"]
    assert p.read_bytes() == before
    assert json.loads(snap.read_text())["undone"] is True
    with pytest.raises(cw.CoverWriteSkipped, match="no names"):
        cn.undo_names(p, snap)


def test_undo_after_a_later_edit_takes_out_only_the_added_frames(tmp_path) -> None:
    p = stripped(tmp_path / "a.mp3")
    snap = snap_for(tmp_path, 1, p)
    cn.put_names(p, {"title": "Song", "album": "Live"}, snapshot_path=snap, run_id="r" * 32, track_id=1)
    # A tagger adds a comment afterwards.
    parsed = cw._parse(p, "id3")
    audio = p.read_bytes()[parsed.head_len:]
    comm = cw._Frame("COMM", 0, b"\x03eng\x00by sam")
    p.write_bytes(cw._id3_bytes(parsed, [*parsed.frames, comm]) + audio)
    assert cn.undo_names(p, snap) == ["title", "album"]
    assert [f[0] for f in frames_of(p)] == ["APIC", "TPE1", "COMM"]
    assert names_of(p) == (None, "alex", None)


def test_a_bare_mp3_gets_a_tag_and_undo_removes_it(tmp_path) -> None:
    p = tmp_path / "a.mp3"
    p.write_bytes(mw.silent_mp3())
    before = p.read_bytes()
    snap = snap_for(tmp_path, 1, p)
    cn.put_names(p, {"title": "Song"}, snapshot_path=snap, run_id="r" * 32, track_id=1)
    assert names_of(p)[0] == "Song"
    cn.undo_names(p, snap)
    assert p.read_bytes() == before


def test_runs_are_listed_and_their_snapshots_found(tmp_path) -> None:
    folder = tmp_path / "originals"
    a, b = stripped(tmp_path / "a.mp3"), stripped(tmp_path / "b.mp3")
    cn.put_names(a, {"title": "A"}, snapshot_path=snap_for(tmp_path, 1, a), run_id="a" * 32, track_id=1)
    cn.put_names(b, {"title": "B"}, snapshot_path=snap_for(tmp_path, 2, b), run_id="a" * 32, track_id=2)
    cn.undo_names(b, snap_for(tmp_path, 2, b))
    runs = cn.list_runs(folder)
    assert [(r["run_id"], r["files"], r["undone"]) for r in runs] == [("a" * 32, 2, 1)]
    assert [s["track_id"] for _p, s in cn.run_snapshots("a" * 32, folder)] == [1, 2]
    assert cn.run_snapshots("b" * 32, folder) == []
    # A record moved under another name isn't taken for its file.
    (folder / "9-0000000000000000.names.json").write_text(
        snap_for(tmp_path, 1, a).read_text())
    assert len(cn.run_snapshots("a" * 32, folder)) == 2


# ─── 4. The plan the confirmation shows ──────────────────────────────────


def _result() -> dict:
    def item(tid, path, group, missing, library, names=None, problem=None):
        return {"track_id": tid, "path": path, "folder": path.rsplit("/", 1)[0] if "/" in path else ".",
                "group": group, "missing": missing, "library": library, "problem": problem,
                "names": names or {n: {"group": group, "reason": "x"} for n in missing}}
    return {"items": [
        item(1, "alex/Live/01.mp3", "lost", ["title", "year"], {"title": "One", "year": "1999"}),
        item(2, "alex/Live/02.mp3", "lost", ["title", "artist"], {"title": "Two", "artist": "alex"},
             names={"title": {"group": "lost", "reason": "x"}, "artist": {"group": "unknown", "reason": "x"}}),
        item(3, "a.mp3", "never", ["title"], {"title": "Three"}),
        item(4, "b.mp3", "unknown", ["album"], {"album": "Four"}),
        item(5, "c.flac", "lost", ["title"], {"title": "Five"}),
        item(6, "d.mp3", "unknown", ["title"], {"title": "Six"}, problem="the file's tag is damaged"),
        item(7, "e.mp3", "lost", ["genre"], {"genre": "Rock"}),
    ]}


def test_the_plan_lists_exactly_the_names_per_file_with_counts() -> None:
    p = cn.plan(_result(), [1, 2, 3, 4, 5, 6, 7, 99, 1])
    assert [(f["track_id"], f["names"]) for f in p["files"]] == [
        (1, {"title": "One"}), (2, {"title": "Two", "artist": "alex"}),
        (3, {"title": "Three"}), (4, {"album": "Four"})]
    assert p["total"] == 4 and p["names"] == 5
    assert p["folders"] == [{"folder": "alex/Live", "count": 2}, {"folder": ".", "count": 2}]
    assert p["groups"] == {"lost": 2, "never": 1, "unknown": 1}
    assert p["name_groups"] == {"lost": 2, "never": 1, "unknown": 2} and p["maybe_new"] == 3
    assert {x["track_id"]: x["reason"] for x in p["left_out"]} == {
        5: "not an MP3 file", 6: "its tag doesn't read",
        7: "no title, artist or album to put back", 99: "not in the check's list"}


def test_the_plan_takes_only_the_ticked_files() -> None:
    p = cn.plan(_result(), [3])
    assert [f["track_id"] for f in p["files"]] == [3] and p["left_out"] == []
    assert cn.plan(None, [3])["files"] == []


# ─── 5. The routes and the paced job ─────────────────────────────────────


def _client():
    from fastapi.testclient import TestClient

    from web.backend.main import app

    return TestClient(app, headers={"X-Requested-With": "domovoi-tests"})


def test_the_names_routes_are_admin_only() -> None:
    from domovoi.admin_auth import require_admin_mutation, require_admin_read
    from web.backend.api import library_tools

    seen = {}
    for r in library_tools.router.routes:
        if "/cover-art/names" in r.path:
            for m in r.methods:
                seen[(m, r.path.removeprefix("/api/music/library-tools"))] = {
                    d.call for d in r.dependant.dependencies}
    assert set(seen) == {
        ("POST", "/cover-art/names/preview"), ("POST", "/cover-art/names"),
        ("GET", "/cover-art/names"), ("POST", "/cover-art/names/undo-run"),
        ("POST", "/cover-art/names/{track_id}/undo")}
    for (m, _p), deps in seen.items():
        assert (require_admin_read if m == "GET" else require_admin_mutation) in deps


def _wait(c, path: str, key=lambda d: d["state"]) -> dict:
    for _ in range(200):
        d = c.get(path).json()
        if key(d) != "running":
            return d
        time.sleep(0.05)
    raise AssertionError("the job didn't finish")


@requires_db
def test_the_repair_runs_as_one_paced_job_with_undo(tmp_path, monkeypatch) -> None:
    import threading

    from domovoi import admin_auth
    from web.backend.api import library_tools
    from web.backend.main import app

    music = tmp_path / "music"
    monkeypatch.setattr(settings, "music_dir", str(music))
    monkeypatch.setattr(settings, "cover_art_dir", str(tmp_path / "cover_art"))
    monkeypatch.setattr(library_tools, "_check_job", library_tools._CheckJob())
    monkeypatch.setattr(library_tools, "_names_job", library_tools._NamesJob())
    run("TRUNCATE library_tracks RESTART IDENTITY CASCADE")
    files = [stripped(music / "alex" / f"{i}.mp3") for i in (1, 2, 3)]
    before = [f.read_bytes() for f in files]
    ids = []
    for i, f in enumerate(files, start=1):
        ids.append(int(run("INSERT INTO library_tracks (file_path, title, artist, album) "
                           "VALUES (:p, :t, 'alex', 'Live') RETURNING id",
                           {"p": str(f), "t": f"Song {i}"})[0][0]))
        run("INSERT INTO library_cover_art (track_id, state, written_at) VALUES (:t, 'written', now())",
            {"t": ids[-1]})
    gate = threading.Event()
    pauses: list[int] = []

    async def pause() -> None:
        pauses.append(1)
        import anyio
        await anyio.to_thread.run_sync(gate.wait, 10)

    monkeypatch.setattr(library_tools, "_names_pause", pause)
    base = "/api/music/library-tools/cover-art"
    app.dependency_overrides[admin_auth.require_admin_read] = lambda: None
    app.dependency_overrides[admin_auth.require_admin_mutation] = lambda: None
    try:
        with _client() as c:
            # Only from the check's list.
            assert c.post(f"{base}/names", json={"track_ids": ids, "digest": "0" * 64}).status_code == 409
            assert c.post(f"{base}/names/preview", json={"track_ids": ids}).status_code == 409
            c.post(f"{base}/check")
            done = _wait(c, f"{base}/check")
            assert done["result"]["suspects"] == 3
            prev = c.post(f"{base}/names/preview", json={"track_ids": ids}).json()
            assert prev["total"] == 3 and prev["names"] == 6
            assert prev["folders"] == [{"folder": "alex", "count": 3}]
            # One job; a second press answers with the running one.
            # A start must carry the confirmed plan's digest, and the same plan.
            assert c.post(f"{base}/names", json={"track_ids": ids}).status_code == 422
            wrong = c.post(f"{base}/names", json={"track_ids": ids[:2], "digest": prev["digest"]})
            assert wrong.status_code == 409 and wrong.json()["detail"] == library_tools.PLAN_CHANGED
            first = c.post(f"{base}/names", json={"track_ids": ids, "digest": prev["digest"]}).json()
            assert first["state"] == "running" and first["kind"] == "write" and first["total"] == 3
            again = c.post(f"{base}/names", json={"track_ids": ids[:1], "digest": prev["digest"]}).json()
            assert again["run_id"] == first["run_id"] and again["total"] == 3
            for _ in range(200):                                   # the first file, then the pause
                mid = c.get(f"{base}/names").json()["job"]
                if mid["done"]:
                    break
                time.sleep(0.05)
            assert mid["state"] == "running" and mid["done"] == 1 and pauses == [1]
            # No per-file Undo while the run goes.
            busy = c.post(f"{base}/names/{ids[0]}/undo")
            assert busy.status_code == 409 and "running" in busy.json()["detail"]
            gate.set()
            d = _wait(c, f"{base}/names", key=lambda d: d["job"]["state"])
            job = d["job"]
            assert job["state"] == "done" and job["done"] == job["total"] == 3
            assert job["counts"] == {"written": 3} and len(pauses) == 2   # between files only
            assert {tuple(r["fields"]) for r in job["results"]} == {("title", "album")}
            assert d["runs"][0]["run_id"] == first["run_id"] and d["runs"][0]["files"] == 3
            assert names_of(files[0]) == ("Song 1", "alex", "Live")
            # Undo one file, then the rest of the run.
            r = c.post(f"{base}/names/{ids[0]}/undo")
            assert r.status_code == 200 and r.json()["fields"] == ["title", "album"]
            assert files[0].read_bytes() == before[0]
            assert c.post(f"{base}/names/{ids[0]}/undo").status_code == 409
            u = c.post(f"{base}/names/undo-run", json={"run_id": first["run_id"]}).json()
            assert u["kind"] == "undo" and u["total"] == 2
            d = _wait(c, f"{base}/names", key=lambda d: d["job"]["state"])
            assert d["job"]["counts"] == {"undone": 2}
            assert [f.read_bytes() for f in files] == before
            assert c.post(f"{base}/names/undo-run", json={"run_id": first["run_id"]}).status_code == 404
            assert c.post(f"{base}/names/undo-run", json={"run_id": "../x"}).status_code == 422
    finally:
        gate.set()
        app.dependency_overrides.pop(admin_auth.require_admin_read, None)
        app.dependency_overrides.pop(admin_auth.require_admin_mutation, None)


@requires_db
def test_a_name_changed_since_the_check_is_skipped(tmp_path, monkeypatch) -> None:
    from domovoi import admin_auth
    from web.backend.api import library_tools
    from web.backend.main import app

    music = tmp_path / "music"
    monkeypatch.setattr(settings, "music_dir", str(music))
    monkeypatch.setattr(settings, "cover_art_dir", str(tmp_path / "cover_art"))
    monkeypatch.setattr(library_tools, "_check_job", library_tools._CheckJob())
    monkeypatch.setattr(library_tools, "_names_job", library_tools._NamesJob())
    monkeypatch.setattr(cn, "PACE_SEC", 0)
    run("TRUNCATE library_tracks RESTART IDENTITY CASCADE")
    f = stripped(music / "a.mp3")
    g = stripped(music / "b.mp3")
    before = f.read_bytes()
    tid = int(run("INSERT INTO library_tracks (file_path, title, artist) VALUES (:p, 'Song', 'alex') "
                  "RETURNING id", {"p": str(f)})[0][0])
    tid2 = int(run("INSERT INTO library_tracks (file_path, title, artist) VALUES (:p, 'Other', 'alex') "
                   "RETURNING id", {"p": str(g)})[0][0])
    for t in (tid, tid2):
        run("INSERT INTO library_cover_art (track_id, state, written_at) VALUES (:t, 'written', now())",
            {"t": t})
    base = "/api/music/library-tools/cover-art"
    app.dependency_overrides[admin_auth.require_admin_read] = lambda: None
    app.dependency_overrides[admin_auth.require_admin_mutation] = lambda: None
    try:
        with _client() as c:
            c.post(f"{base}/check")
            _wait(c, f"{base}/check")
            prev = c.post(f"{base}/names/preview", json={"track_ids": [tid, tid2]}).json()
            # Between the confirmation and each file: a rename, a move.
            run("UPDATE library_tracks SET title = 'Renamed' WHERE id = :t", {"t": tid})
            moved = music / "moved" / "b.mp3"
            moved.parent.mkdir()
            g.replace(moved)
            run("UPDATE library_tracks SET file_path = :p WHERE id = :t", {"p": str(moved), "t": tid2})
            c.post(f"{base}/names", json={"track_ids": [tid, tid2], "digest": prev["digest"]})
            job = _wait(c, f"{base}/names", key=lambda d: d["job"]["state"])["job"]
    finally:
        app.dependency_overrides.pop(admin_auth.require_admin_read, None)
        app.dependency_overrides.pop(admin_auth.require_admin_mutation, None)
    assert job["counts"] == {"skipped": 2}
    reasons = {r["track_id"]: r["reason"] for r in job["results"]}
    assert reasons == {tid: "the library's names changed since the check",
                       tid2: "the song's file moved since the check"}
    assert f.read_bytes() == before and names_of(music / "moved" / "b.mp3")[0] is None



# ─── 6. Review fixes ─────────────────────────────────────────────────────


def v1_block(title: str = "", artist: str = "", album: str = "") -> bytes:
    def f(s: str) -> bytes:
        return s.encode("latin-1")[:30].ljust(30, b"\x00")
    return b"TAG" + f(title) + f(artist) + f(album) + b"1999" + b"\x00" * 30 + b"\xff"


def test_a_name_in_the_id3v1_tag_is_never_called_lost(tmp_path) -> None:
    p = stripped(tmp_path / "music" / "x.mp3")
    p.write_bytes(p.read_bytes() + v1_block(title="Song", album="Live"))
    assert cc.id3v1_names(p) == {"title": "Song", "album": "Live"}
    doc = cc.check([_row(p)], music_root=(tmp_path / "music").resolve())
    names = doc["items"][0]["names"]
    assert names == {"title": {"group": "unknown", "reason": "id3v1"},
                     "album": {"group": "unknown", "reason": "id3v1"}}
    assert doc["items"][0]["group"] == "unknown"


def test_the_check_names_empty_frames_and_the_plan_leaves_them_out(tmp_path) -> None:
    p = mp3(tmp_path / "music" / "x.mp3", [frame(b"APIC", apic(NEW)), frame(b"TIT2", b"\x03"),
                                          frame(b"TPE1", txt("alex"))])
    doc = cc.check([_row(p)], music_root=(tmp_path / "music").resolve())
    it = doc["items"][0]
    assert it["missing"] == ["title", "album"] and it["empty_frames"] == ["title"]
    plan = cn.plan(doc, [it["track_id"]])
    assert plan["files"][0]["names"] == {"album": "Live"}           # the title can't be written
    only_title = dict(it, missing=["title"])
    p2 = cn.plan({"items": [only_title]}, [it["track_id"]])
    assert p2["files"] == [] and "empty frame" in p2["left_out"][0]["reason"]


def test_the_plan_digest_binds_the_names() -> None:
    a = cn.plan(_result(), [1, 2])
    b = cn.plan(_result(), [1, 2])
    assert a["digest"] == b["digest"] and len(a["digest"]) == 64
    changed = _result()
    changed["items"][0]["library"]["title"] = "Other"
    assert cn.plan(changed, [1, 2])["digest"] != a["digest"]
    assert cn.plan(_result(), [1])["digest"] != a["digest"]


def test_a_record_left_by_a_crash_before_the_rename_is_stale(tmp_path) -> None:
    p = stripped(tmp_path / "a.mp3")
    before = p.read_bytes()
    snap = snap_for(tmp_path, 1, p)
    snap.parent.mkdir(parents=True)
    raw = cw._parse(p, "id3").raw
    stale = {"kind": "names", "track_id": 1, "file_path": str(p), "run_id": "a" * 32, "at": 1.0,
             "fields": ["title"], "added": [], "before_tag_sha256": cw._sha(raw), "pending": True}
    snap.write_text(json.dumps(stale))
    # Undo has nothing to take out: the record goes.
    with pytest.raises(cw.CoverWriteSkipped, match="stopped first"):
        cn.undo_names(p, snap)
    assert not snap.exists() and p.read_bytes() == before
    # And a new repair isn't blocked by one.
    snap.write_text(json.dumps(stale))
    assert cn.put_names(p, {"title": "Song"}, snapshot_path=snap, run_id="b" * 32,
                        track_id=1).fields == ["title"]
    assert json.loads(snap.read_text())["run_id"] == "b" * 32


def test_a_pending_record_whose_write_went_in_still_blocks(tmp_path) -> None:
    p = stripped(tmp_path / "a.mp3")
    snap = snap_for(tmp_path, 1, p)
    cn.put_names(p, {"title": "Song"}, snapshot_path=snap, run_id="a" * 32, track_id=1)
    data = json.loads(snap.read_text())
    data["pending"] = True                  # the record after the rename wasn't saved
    snap.write_text(json.dumps(data))
    with pytest.raises(cw.CoverWriteSkipped, match="undo that first"):
        cn.put_names(p, {"album": "Live"}, snapshot_path=snap, run_id="b" * 32, track_id=1)


def test_undo_with_an_id3v1_tag_at_the_end(tmp_path) -> None:
    p = stripped(tmp_path / "a.mp3")
    p.write_bytes(p.read_bytes() + v1_block(title="Old title"))
    snap = snap_for(tmp_path, 1, p)
    cn.put_names(p, {"title": "Song"}, snapshot_path=snap, run_id="a" * 32, track_id=1)
    assert names_of(p)[0] == "Song"
    # A tagger adds a frame afterwards, so only the added frame can come out;
    # the reader then falls back to the ID3v1 title, which is fine.
    parsed = cw._parse(p, "id3")
    rest = p.read_bytes()[parsed.head_len:]
    p.write_bytes(cw._id3_bytes(parsed, [*parsed.frames, cw._Frame("COMM", 0, b"\x03eng\x00x")]) + rest)
    assert cn.undo_names(p, snap) == ["title"]
    assert [f[0] for f in frames_of(p)] == ["APIC", "TPE1", "COMM"]
    assert names_of(p)[0] == "Old title"


@requires_db
def test_undo_run_rechecks_the_job_after_reading_the_records(tmp_path, monkeypatch) -> None:
    from domovoi import admin_auth
    from web.backend.api import library_tools
    from web.backend.main import app

    job = library_tools._NamesJob()
    monkeypatch.setattr(library_tools, "_names_job", job)
    started = []
    monkeypatch.setattr(library_tools, "_start_names_job", lambda *a, **k: started.append(a) or {})

    def records(run_id):
        # Another press starts a job while this one reads the records.
        job.state, job.kind, job.run_id = "running", "undo", run_id
        return [(tmp_path / "x.names.json", {"track_id": 1})]

    monkeypatch.setattr(library_tools.cover_art_names, "run_snapshots", records)
    app.dependency_overrides[admin_auth.require_admin_mutation] = lambda: None
    try:
        with _client() as c:
            r = c.post("/api/music/library-tools/cover-art/names/undo-run", json={"run_id": "c" * 32})
    finally:
        app.dependency_overrides.pop(admin_auth.require_admin_mutation, None)
    assert r.status_code == 200 and r.json()["state"] == "running" and started == []


# ─── bound to the file that was listed (security review R7F-MEDIA-1) ─────


def test_a_file_replaced_since_the_check_gets_no_names(tmp_path) -> None:
    """The check read one file; another was saved at the same path since.
    The names were meant for the first: the second is left alone."""
    from domovoi import cover_art_check

    p = tmp_path / "song.mp3"
    p.write_bytes(mw.silent_mp3())
    listed = cover_art_check.file_key(p)
    assert listed is not None
    p.write_bytes(mw.silent_mp3() + b"another recording")
    with pytest.raises(cw.CoverWriteSkipped, match="changed since the check"):
        cn.put_names(p, {"title": "Song"}, snapshot_path=snap_for(tmp_path, 1, p),
                     run_id="r" * 32, track_id=1, expect_file_key=listed)
    assert p.read_bytes() == mw.silent_mp3() + b"another recording"
    # The file as listed: written.
    res = cn.put_names(p, {"title": "Song"}, snapshot_path=snap_for(tmp_path, 1, p),
                       run_id="r" * 32, track_id=1, expect_file_key=cover_art_check.file_key(p))
    assert res.fields == ["title"]


def test_the_plan_digest_binds_the_file_that_was_listed() -> None:
    a = _result()
    for it in a["items"]:
        it["file_key"] = "k1"
    b = _result()
    for it in b["items"]:
        it["file_key"] = "k2"
    pa, pb = cn.plan(a, [1, 2]), cn.plan(b, [1, 2])
    assert pa["files"] and pa["files"][0]["file_key"] == "k1"
    assert pa["digest"] != pb["digest"]


def test_a_plan_entry_without_a_file_key_is_never_applied(monkeypatch) -> None:
    """R7F-MEDIA-1: a check from before files were fingerprinted, or a file
    the check couldn't fingerprint, binds nothing: the run is refused as a
    changed list, and a run that holds one anyway skips it."""
    import asyncio

    from domovoi import admin_auth
    from web.backend.api import library_tools
    from web.backend.main import app

    job = library_tools._CheckJob()
    job.state, job.result = "done", _result()          # no file_key anywhere
    monkeypatch.setattr(library_tools, "_check_job", job)
    monkeypatch.setattr(library_tools, "_names_job", library_tools._NamesJob())
    base = "/api/music/library-tools/cover-art"
    app.dependency_overrides[admin_auth.require_admin_read] = lambda: None
    app.dependency_overrides[admin_auth.require_admin_mutation] = lambda: None
    try:
        with _client() as c:
            prev = c.post(f"{base}/names/preview", json={"track_ids": [1, 2]}).json()
            assert prev["files"]
            r = c.post(f"{base}/names", json={"track_ids": [1, 2], "digest": prev["digest"]})
            assert r.status_code == 409
            assert r.json()["detail"] == library_tools.PLAN_CHANGED
            assert library_tools._names_job.state != "running"
    finally:
        app.dependency_overrides.pop(admin_auth.require_admin_read, None)
        app.dependency_overrides.pop(admin_auth.require_admin_mutation, None)
    one = asyncio.run(library_tools._names_one(dict(prev["files"][0]), "r" * 32))
    assert one["outcome"] == "skipped" and one["reason"] == library_tools.PLAN_CHANGED
