"""Opt-in end-to-end test: Unison lyrics download with attribution tags.

Network test — skipped unless ``MUSICDWN_E2E=1`` is set::

    MUSICDWN_E2E=1 .venv/bin/python -m pytest tests/test_e2e_unison.py -q -s

Target: Justice – "Explorer" (``https://music.youtube.com/watch?v=Ugr4KKK_SqY``),
a track with a known word-level Unison sheet (PROGRESS.md §2 live probe).
The run uses ``--provider unison`` so the lyrics can only come from Unison.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("MUSICDWN_E2E"),
    reason="network e2e test; set MUSICDWN_E2E=1 to run")

REPO = Path(__file__).resolve().parents[1]
URL = "https://music.youtube.com/watch?v=Ugr4KKK_SqY"  # Justice - Explorer
SONG_URL = "https://unison.betterlyrics.org/song/Ugr4KKK_SqY"
_WORD_STAMP_RE = re.compile(r"<\d{2}:\d{2}\.\d{2}>")


def _download(tmp_path: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(REPO / "musicdwn.py"), "download", URL,
         "-o", str(tmp_path), "--provider", "unison"],
        capture_output=True, text=True, timeout=300)


def _opus_file(tmp_path: Path) -> Path:
    files = list(tmp_path.rglob("*.opus"))
    assert files, "no opus file produced"
    return files[0]


def test_unison_word_synced_lyrics_with_source_tag(tmp_path):
    from mutagen.oggopus import OggOpus

    # ---- first run: real download, Unison-only provider order ----
    proc = _download(tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "lyrics: word-synced (unison)" in proc.stdout, \
        f"summary missing word-synced (unison):\n{proc.stdout}\n{proc.stderr}"

    path = _opus_file(tmp_path)
    tags = OggOpus(str(path)).tags
    assert tags is not None, "no Vorbis comment block in downloaded file"
    assert "LYRICS" in tags and "LYRICS_SOURCE" in tags

    lyrics = str(tags["LYRICS"][0])
    # The Unison sheet is word-level TTML -> embedded as enhanced LRC.
    assert _WORD_STAMP_RE.search(lyrics), \
        f"LYRICS is not enhanced LRC:\n{lyrics[:400]}"

    source = str(tags["LYRICS_SOURCE"][0])
    assert source, "LYRICS_SOURCE tag is empty"
    assert source.startswith("Unison (Better Lyrics)")
    assert SONG_URL in source
    # D5 shape: "Unison (Better Lyrics)[ — submitted by …(url)] — <songUrl>"
    segments = source.split(" — ")
    assert segments[0] == "Unison (Better Lyrics)"
    assert segments[-1] == SONG_URL
    middle = segments[1:-1]
    assert len(middle) <= 1
    if middle:
        assert middle[0].startswith("submitted by "), middle[0]

    # ---- re-run: idempotent skip, tags intact and unchanged ----
    proc2 = _download(tmp_path)
    assert proc2.returncode == 0, proc2.stdout + proc2.stderr
    assert "skipped (already downloaded, lyrics present)" in proc2.stdout, \
        f"re-run summary unexpected:\n{proc2.stdout}\n{proc2.stderr}"

    tags2 = OggOpus(str(path)).tags
    assert tags2 is not None
    assert "LYRICS" in tags2 and "LYRICS_SOURCE" in tags2
    assert str(tags2["LYRICS"][0]) == lyrics
    assert str(tags2["LYRICS_SOURCE"][0]) == source