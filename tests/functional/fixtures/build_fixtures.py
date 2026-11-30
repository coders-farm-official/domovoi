"""Generate disposable media + feed fixtures for one functional-test run.

Everything here is synthetic (ffmpeg sine tones, hand-written RSS) so a
run never depends on the internet and every run starts from identical
data. Called by ft.py; can also be run standalone:

    python build_fixtures.py <run_dir> <feed_port>

Layout produced under <run_dir>:
    home/.domovoi/audiobooks/   two books: a chaptered .m4b and a folder book
    home/.domovoi/podcasts/     empty (the poller fills it)
    home/Pictures/              3 tiny images (png landscape, jpg, png portrait)
    home/Pictures/Clips/        ft-clip-testsrc.mp4  (2 s, 320x180, testsrc + silence)
    home/Documents/             notes.md, data.csv (+ budget.xlsx when openpyxl imports)
    home/Documents/Videos/      ft-clip-smpte.mp4    (2 s, 320x180, smptebars + silence)
    feeds/podcast/feed.xml      3-episode podcast, enclosures served locally
    feeds/podcast/ep*.mp3       the episode audio
    feeds/news/*.xml            two news RSS feeds with 5 items each
    feeds/news/article*.html    link targets so nothing 404s
    manifest.json               names/counts the checklists assert against

There is no videos_dir in the product: the Videos page walks EVERY Files
library (core:music/audiobooks/podcasts/documents/pictures) for video
extensions, so the two clips live in two different libraries (Pictures and
Documents) to make "across libraries" true. They deliberately avoid Music:
the core's library indexer treats .mp4 as an audio track and would add a
bogus row to the music library on --with-core runs. build_all(skip=...)
omits a group (`ft.py up --skip-fixture videos`) for empty-state cards.

NOT built by build_all (on demand only):
    home/Music/{hearth,cellar}_0N.mp3   the 12-track MUSIC_LIBRARY pack — rendered by
                                        `ft.py seed library` / `seed android`, which also
                                        insert the library_tracks rows (a bare `up` keeps
                                        0 rows for the empty-state cards)
    build_push_fixture(kind, dir)       one tiny file for `at.py push --fixture <kind>`
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path

FFMPEG = "ffmpeg"


def _run(cmd: list[str]) -> None:
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"ffmpeg failed: {' '.join(cmd)}\n{r.stderr[-2000:]}")


def _tone(out: Path, seconds: int, freq: int, codec: list[str], meta: dict[str, str],
          extra_inputs: list[str] | None = None) -> None:
    """Render `seconds` of a sine tone to `out` with the given codec + tags."""
    cmd = [FFMPEG, "-y", "-loglevel", "error",
           "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds}"]
    if extra_inputs:
        cmd += extra_inputs
    for k, v in meta.items():
        cmd += ["-metadata", f"{k}={v}"]
    cmd += codec + [str(out)]
    _run(cmd)


def build_audiobooks(root: Path) -> dict:
    root.mkdir(parents=True, exist_ok=True)

    # Book 1: single chaptered .m4b (3 chapters over 30 s).
    ffmeta = root / "_book1.ffmeta"
    chapters = [("Chapter 1 - Arrival", 0, 10000),
                ("Chapter 2 - The Cellar", 10000, 20000),
                ("Chapter 3 - Departure", 20000, 30000)]
    lines = [";FFMETADATA1", "title=The Hearth Spirit", "artist=Test Narrator",
             "album=The Hearth Spirit", "album_artist=Test Author", "genre=Audiobook"]
    for title, start, end in chapters:
        lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={start}", f"END={end}", f"title={title}"]
    ffmeta.write_text("\n".join(lines) + "\n", encoding="utf-8")
    book1 = root / "The Hearth Spirit.m4b"
    _run([FFMPEG, "-y", "-loglevel", "error",
          "-f", "lavfi", "-i", "sine=frequency=330:duration=30",
          "-i", str(ffmeta), "-map_metadata", "1",
          "-c:a", "aac", "-b:a", "48k", "-f", "mp4", str(book1)])
    ffmeta.unlink()

    # Book 2: per-chapter folder of mp3s.
    book2 = root / "Cellar Tales"
    book2.mkdir(exist_ok=True)
    chap_names = ["01 - Intro", "02 - Middle", "03 - End"]
    for i, name in enumerate(chap_names, start=1):
        _tone(book2 / f"{name}.mp3", 10, 220 + 55 * i,
              ["-c:a", "libmp3lame", "-b:a", "48k"],
              {"title": name[5:], "artist": "Test Narrator", "album": "Cellar Tales",
               "track": str(i), "genre": "Audiobook"})

    return {
        "count": 2,
        "books": [
            {"title": "The Hearth Spirit", "kind": "m4b", "chapters": [c[0] for c in chapters]},
            {"title": "Cellar Tales", "kind": "folder", "chapters": [n[5:] for n in chap_names]},
        ],
    }


def build_podcast(feeds: Path, base_url: str) -> dict:
    d = feeds / "podcast"
    d.mkdir(parents=True, exist_ok=True)
    # Square artwork so the page has something to render.
    _run([FFMPEG, "-y", "-loglevel", "error", "-f", "lavfi",
          "-i", "color=c=0xE07A2E:s=300x300", "-frames:v", "1", str(d / "art.png")])
    now = datetime.now(timezone.utc)
    episodes = []
    for i in range(1, 4):
        fname = f"ep{i}.mp3"
        _tone(d / fname, 12, 400 + 60 * i, ["-c:a", "libmp3lame", "-b:a", "48k"],
              {"title": f"Episode {i}", "artist": "Functional Test Podcast"})
        size = (d / fname).stat().st_size
        episodes.append({
            "title": f"Episode {i}: Test Signal {i}",
            "guid": f"ft-podcast-ep-{i}",
            "url": f"{base_url}/podcast/{fname}",
            "size": size,
            "pub": format_datetime(now - timedelta(days=4 - i)),
            "desc": f"Synthetic episode {i} for functional testing.",
        })
    items = "\n".join(f"""    <item>
      <title>{e['title']}</title>
      <guid isPermaLink="false">{e['guid']}</guid>
      <pubDate>{e['pub']}</pubDate>
      <description>{e['desc']}</description>
      <enclosure url="{e['url']}" length="{e['size']}" type="audio/mpeg"/>
      <itunes:duration>00:00:12</itunes:duration>
    </item>""" for e in episodes)
    feed = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
  <channel>
    <title>Functional Test Podcast</title>
    <link>{base_url}/podcast/</link>
    <description>Synthetic show used by the Domovoi web functional tests.</description>
    <itunes:author>Test Host</itunes:author>
    <itunes:image href="{base_url}/podcast/art.png"/>
    <image><url>{base_url}/podcast/art.png</url><title>Functional Test Podcast</title><link>{base_url}/podcast/</link></image>
{items}
  </channel>
</rss>
"""
    (d / "feed.xml").write_text(feed, encoding="utf-8")
    return {
        "feed_url": f"{base_url}/podcast/feed.xml",
        "title": "Functional Test Podcast",
        "episodes": [e["title"] for e in episodes],
    }


def build_news(feeds: Path, base_url: str) -> dict:
    d = feeds / "news"
    d.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    out = {}
    for slug, name in [("tech", "Test Tech Wire"), ("town", "Test Town Gazette")]:
        items = []
        for i in range(1, 6):
            aid = f"{slug}-{i}"
            (d / f"article-{aid}.html").write_text(
                f"<html><body><h1>{name} story {i}</h1><p>Synthetic article body {i}.</p></body></html>",
                encoding="utf-8")
            items.append(f"""    <item>
      <title>{name} story {i}</title>
      <link>{base_url}/news/article-{aid}.html</link>
      <guid isPermaLink="false">ft-news-{aid}</guid>
      <pubDate>{format_datetime(now - timedelta(hours=i))}</pubDate>
      <description>Synthetic {name} item {i} for functional testing.</description>
    </item>""")
        feed = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>{name}</title>
    <link>{base_url}/news/</link>
    <description>Synthetic feed used by the Domovoi web functional tests.</description>
{chr(10).join(items)}
  </channel>
</rss>
"""
        (d / f"{slug}.xml").write_text(feed, encoding="utf-8")
        out[slug] = {"feed_url": f"{base_url}/news/{slug}.xml", "title": name, "items": 5}
    return out


def _still(out: Path, source: str, extra: list[str] | None = None) -> None:
    """One frame of a lavfi video source written as an image (png/jpg by
    extension). Deterministic: frame 0 of testsrc/color never changes."""
    _run([FFMPEG, "-y", "-loglevel", "error", "-f", "lavfi", "-i", source,
          "-frames:v", "1", *(extra or []), str(out)])


def _probe_dims(path: Path) -> tuple[int, int] | None:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height", "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    if r.returncode != 0:
        return None
    parts = r.stdout.strip().split(",")
    try:
        return int(parts[0]), int(parts[1])
    except (ValueError, IndexError):
        return None


def build_pictures(pictures: Path) -> list[dict]:
    """Three tiny images straight into home/Pictures (core:pictures): a
    landscape PNG, a JPEG and a portrait PNG, so the Images tab / Files
    preview get both encoders and both orientations (thumbnail buckets)."""
    pictures.mkdir(parents=True, exist_ok=True)
    specs = [
        ("ft-landscape.png", "testsrc=size=320x240:rate=1", []),
        ("ft-photo.jpg", "smptebars=size=400x300:rate=1", ["-q:v", "4"]),
        ("ft-portrait.png", "color=c=0x2E6FE0:size=240x320:rate=1", []),
    ]
    out = []
    for name, source, extra in specs:
        p = pictures / name
        _still(p, source, extra)
        dims = _probe_dims(p)
        out.append({"name": name, "rel": name, "library": "core:pictures", "size": p.stat().st_size,
                    "width": dims[0] if dims else None, "height": dims[1] if dims else None})
    return out


def build_videos(home: Path) -> list[dict]:
    """Two ~2 s mp4 clips (h264 ultrafast + aac silence, 320x180) in two
    different libraries so the Videos page shows them 'across libraries'."""
    specs = [
        (home / "Pictures" / "Clips" / "ft-clip-testsrc.mp4", "core:pictures", "Clips/ft-clip-testsrc.mp4",
         "testsrc=size=320x180:rate=15:duration=2"),
        (home / "Documents" / "Videos" / "ft-clip-smpte.mp4", "core:documents", "Videos/ft-clip-smpte.mp4",
         "smptebars=size=320x180:rate=15:duration=2"),
    ]
    out = []
    for path, library, rel, source in specs:
        path.parent.mkdir(parents=True, exist_ok=True)
        _run([FFMPEG, "-y", "-loglevel", "error",
              "-f", "lavfi", "-i", source,
              "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono",
              "-t", "2", "-shortest",
              "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
              "-c:a", "aac", "-b:a", "24k",
              "-movflags", "+faststart", "-metadata", f"title={path.stem}", str(path)])
        dims = _probe_dims(path)
        out.append({"name": path.name, "rel": rel, "library": library, "size": path.stat().st_size,
                    "duration_sec": 2, "width": dims[0] if dims else None, "height": dims[1] if dims else None})
    return out


NOTES_MD = """# Functional-test notes

Seeded by `tests/functional/fixtures/build_fixtures.py` — edit freely, the run dir is disposable.

## Checklist

- [x] markdown renders in the doc editor preview
- [ ] save round-trips through PUT /api/documents/text
- [ ] the Files page opens this file with the **Edit** affordance

| column | value |
|---|---|
| library | core:documents |
| kind | doc |

Link: [Domovoi](https://example.invalid/domovoi)
"""

DATA_CSV = """item,qty,unit_price\nOat milk,2,3.49\nBread,1,2.80\nApples,6,0.55\nCoffee beans,1,12.00\n"""


def build_documents(documents: Path) -> list[dict]:
    """Sample documents in the FLAT documents_dir: a markdown note and a
    CSV (both open in the in-page editors), plus a small .xlsx when
    openpyxl is importable (sheet editor / export cards)."""
    documents.mkdir(parents=True, exist_ok=True)
    out = []
    # newline="\n": keep the fixtures byte-identical on Windows (write_text
    # would otherwise translate to CRLF and the editor cards would see \r).
    (documents / "notes.md").write_text(NOTES_MD, encoding="utf-8", newline="\n")
    out.append({"name": "notes.md", "kind": "doc", "editor": "markdown"})
    (documents / "data.csv").write_text(DATA_CSV, encoding="utf-8", newline="\n")
    out.append({"name": "data.csv", "kind": "sheet", "editor": "sheet"})
    try:
        from openpyxl import Workbook
    except Exception:  # noqa: BLE001 - optional on purpose
        out.append({"name": "budget.xlsx", "kind": "sheet", "skipped": "openpyxl not importable"})
    else:
        wb = Workbook()
        ws = wb.active
        ws.title = "Budget"
        ws.append(["category", "planned", "actual"])
        for row in (("groceries", 320, 298.5), ("power", 90, 104.2), ("music", 12, 12)):
            ws.append(list(row))
        ws["E1"] = "total planned"
        ws["F1"] = "=SUM(B2:B4)"
        wb.save(documents / "budget.xlsx")
        out.append({"name": "budget.xlsx", "kind": "sheet", "editor": "sheet", "sheets": ["Budget"]})
    for d in out:
        p = documents / d["name"]
        if p.exists():
            d["size"] = p.stat().st_size
    return out


# ─── music library pack (ft.py seed library / seed android; at.py push --fixture) ──
#
# The 12-track library behind `ft.py seed library`. Row order == insertion
# order == ids on a fresh run (Warm Stones #6, Cellar Door #7, Damp Steps #8,
# Lantern Hum #9, Stone Floor #12).
# Durations differ so "sort by duration" is observable; every file is a mono
# 48 kbps sine tone (5–16 s → 30–100 KB), tagged so MediaStore / the app's
# local-music tab show the same titles when a file is pushed to a device.
MUSIC_LIBRARY = [
    # (slug, title, artist, album, track no, seconds, favorited)
    ("hearth_01", "Hearth Light",  "Hearth Ensemble", "By The Hearth", 1, 12, True),
    ("hearth_02", "Ember Waltz",   "Hearth Ensemble", "By The Hearth", 2, 9,  True),
    ("hearth_03", "Kettle Song",   "Hearth Ensemble", "By The Hearth", 3, 14, False),
    ("hearth_04", "Chimney Sweep", "Hearth Ensemble", "By The Hearth", 4, 7,  False),
    ("hearth_05", "Hearth Smoke",  "Hearth Ensemble", "By The Hearth", 5, 16, False),
    ("hearth_06", "Warm Stones",   "Hearth Ensemble", "By The Hearth", 6, 10, False),
    ("cellar_01", "Cellar Door",   "Cellar Quartet",  "Down Below",    1, 11, True),
    ("cellar_02", "Damp Steps",    "Cellar Quartet",  "Down Below",    2, 6,  False),
    ("cellar_03", "Lantern Hum",   "Cellar Quartet",  "Down Below",    3, 13, False),
    ("cellar_04", "Quiet Jars",    "Cellar Quartet",  "Down Below",    4, 8,  False),
    ("cellar_05", "Old Barrels",   "Cellar Quartet",  "Down Below",    5, 15, False),
    ("cellar_06", "Stone Floor",   "Cellar Quartet",  "Down Below",    6, 5,  False),
]
MUSIC_LIBRARY_BY_SLUG = {t[0]: t for t in MUSIC_LIBRARY}


def build_music_track(slug: str, out_dir: Path, force: bool = False) -> dict:
    """One tagged mp3 from MUSIC_LIBRARY into out_dir/<slug>.mp3. Skips the
    render when the file already exists (deterministic anyway: same tone,
    same tags) unless force."""
    if slug not in MUSIC_LIBRARY_BY_SLUG:
        raise SystemExit(f"unknown music fixture {slug!r}; choose from {', '.join(MUSIC_LIBRARY_BY_SLUG)}")
    _, title, artist, album, trackno, seconds, favorited = MUSIC_LIBRARY_BY_SLUG[slug]
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{slug}.mp3"
    if force or not path.exists():
        # 220 Hz + 11 Hz per track number, per album offset: distinct tones.
        freq = 220 + 11 * trackno + (0 if slug.startswith("hearth") else 60)
        _tone(path, seconds, freq, ["-c:a", "libmp3lame", "-b:a", "48k", "-ac", "1"],
              {"title": title, "artist": artist, "album": album, "track": str(trackno),
               "album_artist": artist, "genre": "Test"})
    return {"slug": slug, "path": str(path), "name": path.name, "title": title, "artist": artist,
            "album": album, "track": trackno, "duration_sec": seconds, "favorited": favorited,
            "size": path.stat().st_size}


def build_music_library(music_dir: Path, force: bool = False) -> list[dict]:
    """All 12 MUSIC_LIBRARY mp3s straight into music_dir (the run home's
    Music/, MUSIC_DIR for both web and core). Not part of build_all: a bare
    throwaway must keep 0 library rows (the empty state); `ft.py seed
    library` / `seed android` call this and insert the rows."""
    return [build_music_track(t[0], music_dir, force=force) for t in MUSIC_LIBRARY]


PUSH_FIXTURE_KINDS = ("txt", "png", "jpg", "mp4", *MUSIC_LIBRARY_BY_SLUG)


def build_push_fixture(kind: str, out_dir: Path) -> Path:
    """A tiny deterministic file for `at.py push --fixture <kind>`: one of the
    MUSIC_LIBRARY slugs (tagged mp3), `txt` (ft-note.txt), `png`
    (ft-landscape.png 320x240), `jpg` (ft-photo.jpg 400x300) or `mp4`
    (ft-clip-testsrc.mp4, 2 s). Cached under out_dir; regenerated only when
    missing."""
    out_dir.mkdir(parents=True, exist_ok=True)
    if kind in MUSIC_LIBRARY_BY_SLUG:
        return Path(build_music_track(kind, out_dir)["path"])
    if kind == "txt":
        p = out_dir / "ft-note.txt"
        if not p.exists():
            p.write_text("functional test push fixture\nline 2\n", encoding="utf-8", newline="\n")
        return p
    if kind == "png":
        p = out_dir / "ft-landscape.png"
        if not p.exists():
            _still(p, "testsrc=size=320x240:rate=1")
        return p
    if kind == "jpg":
        p = out_dir / "ft-photo.jpg"
        if not p.exists():
            _still(p, "smptebars=size=400x300:rate=1", ["-q:v", "4"])
        return p
    if kind == "mp4":
        p = out_dir / "ft-clip-testsrc.mp4"
        if not p.exists():
            _run([FFMPEG, "-y", "-loglevel", "error",
                  "-f", "lavfi", "-i", "testsrc=size=320x180:rate=15:duration=2",
                  "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono",
                  "-t", "2", "-shortest",
                  "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                  "-c:a", "aac", "-b:a", "24k",
                  "-movflags", "+faststart", "-metadata", f"title={p.stem}", str(p)])
        return p
    raise SystemExit(f"unknown push fixture {kind!r}; choose from {', '.join(PUSH_FIXTURE_KINDS)}")


USB_NONCE = "ft00000000000001"          # 16 hex, the shape a real gadget presents
USB_MAC = "02:00:00:f1:00:02"           # distinct from `ft.py seed offline-room`'s ...:00:01


def build_usb_gadget(gadget_dir: Path) -> dict:
    """A folder that scans as a DOMOVOI-SET USB adoption volume once the
    web runs with SATELLITE_ADOPTION_SCAN_DIRS=<gadget_dir> (`ft.py up
    --usb-gadget` does both). device-info.json follows
    satellite/provisioning_protocol.py; the adopt flow writes
    provision.json back into the same folder."""
    gadget_dir.mkdir(parents=True, exist_ok=True)
    doc = {
        "domovoi_setup": 1,
        "nonce": USB_NONCE,
        "mac": USB_MAC,
        "board": "raspberry_pi_zero_2_w",
        "model": "Raspberry Pi Zero 2 W",
        "client_version": None,
        "sat_type": "voice",
        "status": "awaiting_provision",
        "step": None,
        "error": None,
        "profiles_supported": ["xvf3800_usb", "respeaker_2mic_hat"],
    }
    (gadget_dir / "device-info.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8", newline="\n")
    return {"dir": str(gadget_dir), "nonce": USB_NONCE, "mac": USB_MAC, "board": doc["board"],
            "profiles_supported": doc["profiles_supported"], "provision_file": str(gadget_dir / "provision.json")}


def build_all(run_dir: Path, feed_port: int, skip: set[str] | frozenset[str] | tuple[str, ...] = ()) -> dict:
    base_url = f"http://127.0.0.1:{feed_port}"
    home = run_dir / "home"
    skip = set(skip)
    manifest = {
        "base_url": base_url,
        "audiobooks": build_audiobooks(home / ".domovoi" / "audiobooks"),
        "podcast": build_podcast(run_dir / "feeds", base_url),
        "news": build_news(run_dir / "feeds", base_url),
        "pictures": [] if "pictures" in skip else build_pictures(home / "Pictures"),
        "videos": [] if "videos" in skip else build_videos(home),
        "documents": [] if "documents" in skip else build_documents(home / "Documents"),
        "skipped": sorted(skip),
    }
    (home / ".domovoi" / "podcasts").mkdir(parents=True, exist_ok=True)
    for sub in ("Pictures", "Documents", "Music"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit("usage: build_fixtures.py <run_dir> <feed_port> [skip-kind ...]")
    m = build_all(Path(sys.argv[1]), int(sys.argv[2]), skip=set(sys.argv[3:]))
    print(json.dumps(m, indent=2))
