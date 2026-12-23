"""Additional sidecar embedding tests: errors, atomicity, stale files."""

import shutil
import subprocess

import pytest

import musicdwn.embed as embed_mod
from musicdwn.embed import EmbedError, embed_lyrics, has_lyrics
from musicdwn.providers.models import (
    Lyrics,
    LyricsAttribution,
    LyricsLine,
    LyricsType,
    render_attribution,
)


def _lyrics(kind: LyricsType) -> Lyrics:
    if kind == LyricsType.PLAIN:
        return Lyrics(type=kind, provider="test",
                      lines=[LyricsLine(0.0, text="plain words")])
    return Lyrics(type=kind, provider="test",
                  lines=[LyricsLine(1.0, text="timed line")])


@pytest.fixture(autouse=True)
def _no_ffprobe(monkeypatch):
    monkeypatch.setattr("musicdwn.embed._ffprobe_check", lambda path: None)


def test_plain_sidecar_marks_file_and_counts(tmp_path):
    audio = tmp_path / "song.opus"
    audio.write_bytes(b"")
    out = embed_lyrics(audio, _lyrics(LyricsType.PLAIN), "sidecar")
    assert out == tmp_path / "song.txt"
    assert out.read_text(encoding="utf-8") == "plain words"
    assert has_lyrics(audio) is True


def test_unrelated_txt_and_lrc_do_not_count(tmp_path):
    audio = tmp_path / "song.opus"
    audio.write_bytes(b"")
    txt = tmp_path / "song.txt"
    txt.write_text("notes about this track", encoding="utf-8")
    assert has_lyrics(audio) is False
    txt.unlink()
    lrc = tmp_path / "song.lrc"
    lrc.write_text("not a timestamped lyric file", encoding="utf-8")
    assert has_lyrics(audio) is False
    lrc.write_text("[00:01.00]real lyric", encoding="utf-8")
    assert has_lyrics(audio) is True


def test_switching_lyric_type_removes_opposite_sidecar(tmp_path):
    audio = tmp_path / "song.opus"
    audio.write_bytes(b"")
    old_txt = tmp_path / "song.txt"
    old_txt.write_text("old", encoding="utf-8")
    out = embed_lyrics(audio, _lyrics(LyricsType.SYNCED), "sidecar")
    assert out == tmp_path / "song.lrc"
    assert out.exists()
    assert not old_txt.exists()

    old_lrc = out
    out2 = embed_lyrics(audio, _lyrics(LyricsType.PLAIN), "sidecar")
    assert out2 == tmp_path / "song.txt"
    assert out2.exists()
    assert not old_lrc.exists()


def test_sidecar_write_oserror_becomes_embed_error(tmp_path, monkeypatch):
    audio = tmp_path / "song.opus"
    audio.write_bytes(b"")

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("musicdwn.embed.tempfile.mkstemp", fail)
    with pytest.raises(EmbedError):
        embed_lyrics(audio, _lyrics(LyricsType.SYNCED), "sidecar")


def test_failed_atomic_replace_preserves_old_sidecar(tmp_path, monkeypatch):
    audio = tmp_path / "song.opus"
    audio.write_bytes(b"")
    lrc = tmp_path / "song.lrc"
    lrc.write_text("[00:01.00]old content", encoding="utf-8")

    monkeypatch.setattr(
        "musicdwn.embed.os.replace",
        lambda *a, **k: (_ for _ in ()).throw(OSError("replace failed")))
    with pytest.raises(EmbedError):
        embed_lyrics(audio, _lyrics(LyricsType.SYNCED), "sidecar")
    assert lrc.read_text(encoding="utf-8") == "[00:01.00]old content"
    leftovers = [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


def test_sidecar_readback_mismatch_is_reported(tmp_path, monkeypatch):
    audio = tmp_path / "song.opus"
    audio.write_bytes(b"")
    lrc = tmp_path / "song.lrc"

    def fake_embed(path, lyrics):
        lrc.write_text("[00:99.00]wrong", encoding="utf-8")
        return lrc

    monkeypatch.setattr("musicdwn.embed._embed_sidecar", fake_embed)
    with pytest.raises(EmbedError):
        embed_lyrics(audio, _lyrics(LyricsType.SYNCED), "sidecar")


# ---------------------------------------------------------------------- #
# LYRICS_SOURCE attribution embedding (PROGRESS.md §4.3 / T8)
# ---------------------------------------------------------------------- #

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
requires_ffmpeg = pytest.mark.skipif(FFMPEG is None,
                                     reason="ffmpeg not installed")

# Deterministic attribution values; the expected tag value is pinned both
# via render_attribution and as the literal D5 string.
ATTR = LyricsAttribution(
    source="Unison (Better Lyrics)",
    submitter="Bob",
    submitter_url="https://unison.betterlyrics.org/curator/k1",
    page_url="https://unison.betterlyrics.org/song/Ugr4KKK_SqY")
ATTR_OTHER = LyricsAttribution(
    source="Unison (Better Lyrics)",
    submitter="Alice",
    submitter_url="https://unison.betterlyrics.org/curator/k2",
    page_url="https://unison.betterlyrics.org/song/OTHERVIDEO")
EXPECTED_ATTR = (
    "Unison (Better Lyrics) — submitted by Bob "
    "(https://unison.betterlyrics.org/curator/k1) — "
    "https://unison.betterlyrics.org/song/Ugr4KKK_SqY"
)

_EXT_CODEC = {
    ".opus": ["-c:a", "libopus"],
    ".mp3": ["-c:a", "libmp3lame"],
    ".m4a": ["-c:a", "aac"],
}
_CONTAINER_KEY = {".opus": "ogg", ".mp3": "mp3", ".m4a": "mp4"}
SOURCE_KEY_MP4 = "----:com.apple.iTunes:LYRICS_SOURCE"


def _make_audio(tmp_path, ext: str):
    """Generate a real 1 s sine audio fixture with ffmpeg."""
    out = tmp_path / f"song{ext}"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
         "-i", "sine=frequency=440:duration=1", *_EXT_CODEC[ext], str(out)],
        check=True, capture_output=True)
    return out


def _attributed_lyrics(attr=ATTR, kind: LyricsType = LyricsType.SYNCED) -> Lyrics:
    lyrics = _lyrics(kind)
    lyrics.attribution = attr
    return lyrics


def _read_source(path):
    """Read LYRICS_SOURCE back per container; None when absent."""
    ext = path.suffix.lower()
    if ext == ".opus":
        from mutagen.oggopus import OggOpus
        tags = OggOpus(path).tags
        if tags is None or "LYRICS_SOURCE" not in tags:
            return None
        value = tags["LYRICS_SOURCE"]
        if isinstance(value, (list, tuple)):
            value = value[0] if value else ""
        return str(value)
    if ext == ".mp3":
        from mutagen.id3 import ID3, TXXX
        try:
            tags = ID3(path)
        except Exception:
            return None
        frames = [f for f in tags.getall("TXXX")
                  if f.desc == "LYRICS_SOURCE"]
        if not frames:
            return None
        text = frames[0].text
        if isinstance(text, (list, tuple)):
            text = text[0] if text else ""
        return str(text)
    if ext == ".m4a":
        from mutagen.mp4 import MP4
        tags = MP4(path).tags
        if tags is None or SOURCE_KEY_MP4 not in tags:
            return None
        value = tags[SOURCE_KEY_MP4]
        if isinstance(value, (list, tuple)):
            if not value:
                return ""
            value = value[0]
        return bytes(value).decode("utf-8")
    raise AssertionError(f"unexpected extension {ext}")


def _count_source(path) -> int:
    """Count LYRICS_SOURCE occurrences (0 when absent)."""
    ext = path.suffix.lower()
    if ext == ".opus":
        from mutagen.oggopus import OggOpus
        tags = OggOpus(path).tags
        if tags is None or "LYRICS_SOURCE" not in tags:
            return 0
        value = tags["LYRICS_SOURCE"]
        return len(value) if isinstance(value, (list, tuple)) else 1
    if ext == ".mp3":
        from mutagen.id3 import ID3, TXXX
        try:
            tags = ID3(path)
        except Exception:
            return 0
        return len([f for f in tags.getall("TXXX")
                    if f.desc == "LYRICS_SOURCE"])
    if ext == ".m4a":
        from mutagen.mp4 import MP4
        tags = MP4(path).tags
        if tags is None or SOURCE_KEY_MP4 not in tags:
            return 0
        value = tags[SOURCE_KEY_MP4]
        return len(value) if isinstance(value, (list, tuple)) else 1
    raise AssertionError(f"unexpected extension {ext}")


@requires_ffmpeg
@pytest.mark.parametrize("ext", [".opus", ".mp3", ".m4a"])
def test_source_written_and_read_back_exact(ext, tmp_path):
    # Pin the D5 literal once so a format drift fails loudly.
    assert render_attribution(ATTR) == EXPECTED_ATTR
    dest = _make_audio(tmp_path, ext)
    embed_lyrics(dest, _attributed_lyrics(ATTR), "metadata")
    assert _read_source(dest) == EXPECTED_ATTR
    # LYRICS tag is present and readable too.
    assert embed_mod.verify(dest)
    if ext == ".opus":
        from mutagen.oggopus import OggOpus
        assert "LYRICS" in OggOpus(dest).tags
    elif ext == ".mp3":
        from mutagen.id3 import ID3, TXXX, USLT
        tags = ID3(dest)
        descs = ([f.desc for f in tags.getall("USLT")] +
                 [f.desc for f in tags.getall("TXXX")])
        assert "LYRICS" in descs
    else:
        from mutagen.mp4 import MP4
        assert "----:com.apple.iTunes:LYRICS" in MP4(dest).tags


@requires_ffmpeg
def test_mp3_source_is_txxx_not_wxxx(tmp_path):
    from mutagen.id3 import ID3, TXXX, WXXX
    dest = _make_audio(tmp_path, ".mp3")
    embed_lyrics(dest, _attributed_lyrics(ATTR), "metadata")
    tags = ID3(dest)
    frames = [f for f in tags.getall("TXXX")
              if f.desc == "LYRICS_SOURCE"]
    assert len(frames) == 1
    assert not [f for f in tags.getall("WXXX")
                if f.desc == "LYRICS_SOURCE"]
    text = frames[0].text
    if isinstance(text, (list, tuple)):
        assert len(text) == 1
        text = text[0]
    assert str(text) == EXPECTED_ATTR


@requires_ffmpeg
def test_m4a_source_reads_back_and_container_parses(tmp_path):
    if FFPROBE is None:
        pytest.skip("ffprobe not installed")
    from mutagen.mp4 import MP4
    dest = _make_audio(tmp_path, ".m4a")
    embed_lyrics(dest, _attributed_lyrics(ATTR), "metadata")
    value = MP4(dest).tags[SOURCE_KEY_MP4]
    assert isinstance(value, (list, tuple)) and len(value) == 1
    assert bytes(value[0]).decode("utf-8") == EXPECTED_ATTR
    proc = subprocess.run([FFPROBE, "-v", "error", str(dest)],
                          capture_output=True, timeout=30)
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")


@requires_ffmpeg
@pytest.mark.parametrize("ext", [".opus", ".mp3", ".m4a"])
def test_reembed_different_attribution_replaces_without_duplicates(ext,
                                                                   tmp_path):
    dest = _make_audio(tmp_path, ext)
    embed_lyrics(dest, _attributed_lyrics(ATTR), "metadata")
    embed_lyrics(dest, _attributed_lyrics(ATTR_OTHER), "metadata")
    assert _read_source(dest) == render_attribution(ATTR_OTHER)
    assert _count_source(dest) == 1  # no duplicates / stale leftovers


@requires_ffmpeg
@pytest.mark.parametrize("ext", [".opus", ".mp3", ".m4a"])
def test_reembed_without_attribution_removes_source(ext, tmp_path):
    dest = _make_audio(tmp_path, ext)
    embed_lyrics(dest, _attributed_lyrics(ATTR), "metadata")
    embed_lyrics(dest, _lyrics(LyricsType.SYNCED), "metadata")  # no attribution
    assert _read_source(dest) is None
    assert _count_source(dest) == 0
    # LYRICS itself is still there and verified.
    assert embed_mod.verify(dest)


def _tamper_source(path, mode: str) -> None:
    """Remove or corrupt the LYRICS_SOURCE tag after a successful write."""
    ext = path.suffix.lower()
    if ext == ".opus":
        from mutagen.oggopus import OggOpus
        audio = OggOpus(path)
        if mode == "missing":
            del audio.tags["LYRICS_SOURCE"]
        else:
            audio.tags["LYRICS_SOURCE"] = ["WRONG VALUE"]
        audio.save()
    elif ext == ".mp3":
        from mutagen.id3 import ID3, TXXX
        tags = ID3(path)
        for key in list(tags.keys()):
            frame = tags[key]
            if isinstance(frame, TXXX) and frame.desc == "LYRICS_SOURCE":
                del tags[key]
        if mode == "corrupt":
            tags.add(TXXX(encoding=3, desc="LYRICS_SOURCE", text="WRONG VALUE"))
        tags.save(path)
    elif ext == ".m4a":
        from mutagen.mp4 import MP4, MP4FreeForm
        audio = MP4(path)
        if mode == "missing":
            del audio.tags[SOURCE_KEY_MP4]
        else:
            audio.tags[SOURCE_KEY_MP4] = MP4FreeForm(b"WRONG VALUE")
        audio.save()
    else:
        raise AssertionError(f"unexpected extension {ext}")


@requires_ffmpeg
@pytest.mark.parametrize("ext", [".opus", ".mp3", ".m4a"])
@pytest.mark.parametrize("mode", ["missing", "corrupt"])
def test_source_readback_failure_raises_embed_error(ext, mode, monkeypatch,
                                                    tmp_path):
    dest = _make_audio(tmp_path, ext)
    original = embed_mod._WRITERS[_CONTAINER_KEY[ext]]

    def broken_writer(path, lyrics):
        original(path, lyrics)
        _tamper_source(path, mode)

    monkeypatch.setitem(embed_mod._WRITERS, _CONTAINER_KEY[ext],
                        broken_writer)
    with pytest.raises(EmbedError):
        embed_lyrics(dest, _attributed_lyrics(ATTR), "metadata")


def _add_source_only(path) -> None:
    """Write a LYRICS_SOURCE tag without any LYRICS tag."""
    ext = path.suffix.lower()
    if ext == ".opus":
        from mutagen.oggopus import OggOpus
        audio = OggOpus(path)
        # ffmpeg-generated opus files always carry a Vorbis comment block.
        assert audio.tags is not None
        audio.tags["LYRICS_SOURCE"] = ["Unison (Better Lyrics)"]
        audio.save()
    elif ext == ".mp3":
        from mutagen.id3 import ID3, TXXX
        tags = ID3()
        tags.add(TXXX(encoding=3, desc="LYRICS_SOURCE",
                      text="Unison (Better Lyrics)"))
        tags.save(path)
    elif ext == ".m4a":
        from mutagen.mp4 import MP4, MP4FreeForm, MP4Tags
        audio = MP4(path)
        if audio.tags is None:
            audio.tags = MP4Tags()
        audio.tags[SOURCE_KEY_MP4] = MP4FreeForm(
            "Unison (Better Lyrics)".encode("utf-8"))
        audio.save()
    else:
        raise AssertionError(f"unexpected extension {ext}")


@requires_ffmpeg
@pytest.mark.parametrize("ext", [".opus", ".mp3", ".m4a"])
def test_has_lyrics_ignores_source_tag_alone(ext, tmp_path):
    dest = _make_audio(tmp_path, ext)
    _add_source_only(dest)
    assert _read_source(dest) is not None  # the tag really is there
    assert has_lyrics(dest) is False


@requires_ffmpeg
def test_sidecar_mode_writes_no_source_tag(tmp_path):
    from mutagen.oggopus import OggOpus
    dest = _make_audio(tmp_path, ".opus")
    before = dest.read_bytes()
    out = embed_lyrics(dest, _attributed_lyrics(ATTR), "sidecar")
    assert out == tmp_path / "song.lrc"
    assert out.exists()
    assert dest.read_bytes() == before  # audio untouched
    tags = OggOpus(dest).tags
    assert tags is None or "LYRICS_SOURCE" not in tags
    assert has_lyrics(dest) is True  # via the sidecar, not via tags
