"""Opt-in end-to-end test: real download must produce tagged files.

Network test — skipped unless ``MUSICDWN_E2E=1`` is set::

    MUSICDWN_E2E=1 .venv/bin/python -m pytest tests/test_e2e_tags.py -v
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("MUSICDWN_E2E"),
    reason="network e2e test; set MUSICDWN_E2E=1 to run")

REPO = Path(__file__).resolve().parents[1]
URL = "https://music.youtube.com/watch?v=XFyoMu9K6ng"  # PiNKII - Pretty and Depressed


def test_download_writes_metadata_tags(tmp_path):
    from mutagen.oggopus import OggOpus

    proc = subprocess.run(
        [sys.executable, str(REPO / "musicdwn.py"), "download", URL,
         "-o", str(tmp_path), "--no-lyrics"],
        capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stdout + proc.stderr

    files = list(tmp_path.rglob("*.opus"))
    assert files, f"no opus file produced:\n{proc.stdout}\n{proc.stderr}"

    tags = OggOpus(str(files[0])).tags
    assert tags is not None, "no Vorbis comment block in downloaded file"
    assert "TITLE" in tags
    assert "ARTIST" in tags
    assert "ALBUM" in tags
    assert "DATE" in tags
    # YouTube serves WebP thumbnails; they must be converted and embedded
    assert "metadata_block_picture" in tags
    assert str(tags["TITLE"][0]) == "Pretty and Depressed"
    assert str(tags["ARTIST"][0]) == "PiNKII"