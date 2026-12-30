"""Opt-in end-to-end tests: per-provider lyrics discovery + embedding.

Network test — skipped unless ``MUSICDWN_E2E=1`` is set::

    MUSICDWN_E2E=1 .venv/bin/python -m pytest tests/test_e2e_providers.py -q

Each test pins one provider to one live-verified track fixture:

- lrcred:  EI06VJGeIXM (line-synced), 9_knBmFSLNI (word-synced),
           pcAKbKUBUOQ (word-synced)
- lrclib:  OCoThXNF1_U (line-synced), EI06VJGeIXM (word-synced)
- ytmusic: jUWKTz5hAkA (plain), kMK4T9I_Czc (no lyrics on YTM)

Assertions: exit code, summary line and the embedded ``LYRICS`` tag are
strict — type-specific content shape (enhanced LRC word stamps / LRC line
stamps / no stamps) plus non-empty text.  The lyrics-text check is lenient:
a distinctive first line, matched after stamp-stripping, casefolding and
whitespace/punctuation normalization (providers may vary formatting).

The ytmusic tests need the optional ``ytmusicapi`` package and are skipped
without it.  Known provider bugs (see BUGS.md) keep some tracks out of this
file: ytmusic never yields synced lyrics, and one lrc.red match is rejected
by the relevance gate.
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

try:
    import ytmusicapi  # noqa: F401
    HAS_YTMUSICAPI = True
except ImportError:  # pragma: no cover - depends on the environment
    HAS_YTMUSICAPI = False

requires_ytmusicapi = pytest.mark.skipif(
    not HAS_YTMUSICAPI, reason="ytmusicapi not installed (optional extra)")

REPO = Path(__file__).resolve().parents[1]

# --- pinned fixtures (verified live through the real CLI) ---------------- #
URL_RECLAIMANT = "https://music.youtube.com/watch?v=EI06VJGeIXM"  # Reclaimant of Life — I'll Always Kill Myself Too Late
URL_KILLSWITCH = "https://music.youtube.com/watch?v=9_knBmFSLNI"  # mekaloton — KILLSWITCH
URL_JANE = "https://music.youtube.com/watch?v=pcAKbKUBUOQ"        # Breaking Benjamin — The Diary of Jane (Single Version)
URL_AISAGASU = "https://music.youtube.com/watch?v=OCoThXNF1_U"    # ex;curse velvet — Aisagasu eye shadow (2026 Ver)
URL_NINE_THOU = "https://music.youtube.com/watch?v=jUWKTz5hAkA"   # Sharks In Your Mouth — Nine Thou
URL_BLYATSHOT = "https://music.youtube.com/watch?v=kMK4T9I_Czc"   # AIRINITA — BLYATSHOT

# Distinctive first lines for the lenient text assertions.
FRAG_RECLAIMANT = "Starting my car in the cold, stormy winter"
FRAG_KILLSWITCH = "Bit flipping, hard clipping, DIP socket"
FRAG_JANE = "If I had to, I would put myself right beside you"
FRAG_AISAGASU = "吐くほど飲んだ幻を"
FRAG_NINE_THOU = "first things first"

# --- helpers -------------------------------------------------------------- #
_WORD_STAMP_RE = re.compile(r"<\d{1,3}:\d{2}(?:\.\d{1,2})?>")
_LINE_STAMP_RE = re.compile(r"\[\d{1,3}:\d{2}(?:\.\d{1,2})?\]")


def _download(tmp_path: Path, url: str, provider: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(REPO / "musicdwn.py"), "download", url,
         "-o", str(tmp_path), "--provider", provider],
        capture_output=True, text=True, timeout=300)


def _opus_file(tmp_path: Path) -> Path:
    files = list(tmp_path.rglob("*.opus"))
    assert files, "no opus file produced"
    return files[0]


def _lyrics_tag(tmp_path: Path) -> str:
    """The embedded LYRICS tag, asserted present and non-empty."""
    from mutagen.oggopus import OggOpus
    tags = OggOpus(str(_opus_file(tmp_path))).tags
    assert tags is not None, "no Vorbis comment block in downloaded file"
    assert "LYRICS" in tags, "LYRICS tag missing from downloaded file"
    text = str(tags["LYRICS"][0])
    assert text.strip(), "LYRICS tag is empty"
    return text


def _check_fragment(text: str, fragment: str) -> None:
    """Lenient lyrics-text check.

    Strips LRC/enhanced-LRC stamps (word stamps glue fragments like
    ``flip<..>ping``; line stamps separate lines), then compares a
    casefolded, whitespace/punctuation-normalized fragment as a substring.
    """
    body = _WORD_STAMP_RE.sub("", text)
    body = _LINE_STAMP_RE.sub(" ", body)
    norm = " ".join(re.sub(r"[\W_]+", " ", body.casefold()).split())
    frag = " ".join(re.sub(r"[\W_]+", " ", fragment.casefold()).split())
    assert frag, "empty test fragment"
    assert frag in norm, (
        f"lyrics fragment {fragment!r} not found in embedded lyrics:\n{text[:300]}")


def _assert_lyrics_found(tmp_path: Path, url: str, provider: str,
                         label: str, fragment: str) -> str:
    """Strict success contract: exit 0, summary line, non-empty LYRICS tag."""
    proc = _download(tmp_path, url, provider)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert f"lyrics: {label} ({provider})" in proc.stdout, proc.stdout
    assert "Summary: 1 entry" in proc.stdout, proc.stdout
    assert "1 with lyrics" in proc.stdout, proc.stdout
    text = _lyrics_tag(tmp_path)
    _check_fragment(text, fragment)
    return text


class TestLrcRed:
    def test_line_synced_reclaimant_of_life(self, tmp_path):
        text = _assert_lyrics_found(
            tmp_path, URL_RECLAIMANT, "lrcred", "line-synced", FRAG_RECLAIMANT)
        assert _LINE_STAMP_RE.search(text), "LRC line stamps missing"
        assert not _WORD_STAMP_RE.search(text), "line-synced must have no word stamps"

    def test_word_synced_killswitch(self, tmp_path):
        text = _assert_lyrics_found(
            tmp_path, URL_KILLSWITCH, "lrcred", "word-synced", FRAG_KILLSWITCH)
        assert _WORD_STAMP_RE.search(text), "enhanced LRC word stamps missing"
        assert _LINE_STAMP_RE.search(text), "enhanced LRC line stamps missing"

    def test_word_synced_diary_of_jane(self, tmp_path):
        text = _assert_lyrics_found(
            tmp_path, URL_JANE, "lrcred", "word-synced", FRAG_JANE)
        assert _WORD_STAMP_RE.search(text), "enhanced LRC word stamps missing"
        assert _LINE_STAMP_RE.search(text), "enhanced LRC line stamps missing"


class TestLrcLib:
    def test_line_synced_aisagasu_eye_shadow(self, tmp_path):
        text = _assert_lyrics_found(
            tmp_path, URL_AISAGASU, "lrclib", "line-synced", FRAG_AISAGASU)
        assert _LINE_STAMP_RE.search(text), "LRC line stamps missing"
        assert not _WORD_STAMP_RE.search(text), "line-synced must have no word stamps"

    def test_word_synced_reclaimant_of_life(self, tmp_path):
        text = _assert_lyrics_found(
            tmp_path, URL_RECLAIMANT, "lrclib", "word-synced", FRAG_RECLAIMANT)
        assert _WORD_STAMP_RE.search(text), "enhanced LRC word stamps missing"
        assert _LINE_STAMP_RE.search(text), "enhanced LRC line stamps missing"


@requires_ytmusicapi
class TestYtMusic:
    def test_plain_nine_thou(self, tmp_path):
        text = _assert_lyrics_found(
            tmp_path, URL_NINE_THOU, "ytmusic", "plain", FRAG_NINE_THOU)
        assert not _LINE_STAMP_RE.search(text), "plain lyrics must have no LRC stamps"
        assert not _WORD_STAMP_RE.search(text), "plain lyrics must have no word stamps"

    def test_not_found_blyatshot(self, tmp_path):
        # YTM genuinely has no lyrics for this track: the run must report
        # "not found" (exit 1) rather than degrade a broken provider into a
        # false pass — hence the absence of a Provider issues line.
        proc = _download(tmp_path, URL_BLYATSHOT, "ytmusic")
        assert proc.returncode == 1, proc.stdout + proc.stderr
        assert "lyrics: not found" in proc.stdout, proc.stdout
        assert "Provider issues" not in proc.stdout, proc.stdout
        assert "0 with lyrics, 1 without lyrics" in proc.stdout, proc.stdout
        from mutagen.oggopus import OggOpus
        tags = OggOpus(str(_opus_file(tmp_path))).tags
        assert tags is None or "LYRICS" not in tags, "no lyrics expected for this track"