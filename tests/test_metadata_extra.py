"""Additional metadata tests: verification, TRCK, backfill, atomic failure."""

import shutil
import subprocess

import pytest

from musicdwn.embed import EmbedError
from musicdwn.metadata import (
    TrackMeta,
    ensure_metadata,
    has_basic_metadata,
    has_link,
    thumbnail_url,
    write_track_metadata,
)

FFMPEG = shutil.which("ffmpeg")
requires_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not installed")

META = TrackMeta(title="Some Song", artist="Some Artist", album="Some Album",
                 date="2022-10-27", track_number=3, track_total=12)


def _generate(args, out):
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
         "-i", "sine=frequency=440:duration=1", *args, str(out)],
        check=True, capture_output=True)
    return out


@pytest.fixture
def opus_file(tmp_path):
    if FFMPEG is None:
        pytest.skip("ffmpeg not installed")
    return _generate(["-c:a", "libopus"], tmp_path / "fixture.opus")


@pytest.fixture
def mp3_file(tmp_path):
    if FFMPEG is None:
        pytest.skip("ffmpeg not installed")
    return _generate(["-c:a", "libmp3lame"], tmp_path / "fixture.mp3")


@requires_ffmpeg
def test_mp3_uses_standard_trck_frame(mp3_file, tmp_path):
    from mutagen.mp3 import MP3

    dest = tmp_path / "out.mp3"
    shutil.copy(mp3_file, dest)
    write_track_metadata(dest, META)
    tags = MP3(str(dest)).tags
    assert tags is not None
    assert "TRCK" in tags
    assert "TRK" not in tags
    assert str(tags["TRCK"].text[0]) == "3/12"


@requires_ffmpeg
def test_tampered_tag_fails_verification_and_leaves_file_unchanged(
        opus_file, tmp_path, monkeypatch):
    from mutagen.oggopus import OggOpus

    dest = tmp_path / "out.opus"
    shutil.copy(opus_file, dest)
    original_bytes = dest.read_bytes()

    def bad_writer(path, meta, cover):
        audio = OggOpus(str(path))
        if audio.tags is None:
            audio.add_tags()
        audio.tags["TITLE"] = [meta.title + " WRONG"]
        audio.save()

    monkeypatch.setattr("musicdwn.metadata._write_ogg", bad_writer)
    with pytest.raises(EmbedError):
        write_track_metadata(dest, META)
    assert dest.read_bytes() == original_bytes
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".")] == []


@requires_ffmpeg
def test_writer_exception_is_wrapped_and_original_preserved(
        opus_file, tmp_path, monkeypatch):
    dest = tmp_path / "out.opus"
    shutil.copy(opus_file, dest)
    original_bytes = dest.read_bytes()

    def exploding_writer(path, meta, cover):
        raise OSError("disk full")

    monkeypatch.setattr("musicdwn.metadata._write_ogg", exploding_writer)
    with pytest.raises(EmbedError):
        write_track_metadata(dest, META)
    assert dest.read_bytes() == original_bytes


@requires_ffmpeg
def test_empty_title_counts_as_missing_and_backfills(opus_file, tmp_path):
    from mutagen.oggopus import OggOpus

    dest = tmp_path / "out.opus"
    shutil.copy(opus_file, dest)
    audio = OggOpus(str(dest))
    if audio.tags is None:
        audio.add_tags()
    audio.tags["TITLE"] = [""]
    audio.save()
    assert has_basic_metadata(dest) is False

    assert ensure_metadata(
        dest, {"title": "Filled Title", "artist": "Artist"},
        overwrite=False) is True
    tags = OggOpus(str(dest)).tags
    assert str(tags["TITLE"][0]) == "Filled Title"


@requires_ffmpeg
def test_link_only_update_preserves_tags_and_verifies(opus_file, tmp_path):
    from mutagen.oggopus import OggOpus

    dest = tmp_path / "out.opus"
    shutil.copy(opus_file, dest)
    write_track_metadata(dest, META)
    assert has_link(dest) is False

    info = {"title": "Ignored", "artist": "Ignored",
            "webpage_url": "https://example.com/watch?v=abc"}
    assert ensure_metadata(dest, info, overwrite=False) is True
    assert has_link(dest) is True
    tags = OggOpus(str(dest)).tags
    assert str(tags["TITLE"][0]) == "Some Song"
    assert str(tags["LINK"][0]) == "https://example.com/watch?v=abc"


class TestThumbnailSelection:
    def test_largest_dimensions_win_regardless_of_order(self):
        info = {"thumbnails": [
            {"url": "https://i.ytimg.com/vi/x/hqdefault.jpg",
             "width": 480, "height": 360},
            {"url": "https://i.ytimg.com/vi/x/maxresdefault.jpg",
             "width": 1280, "height": 720},
            {"url": "https://i.ytimg.com/vi/x/mqdefault.jpg",
             "width": 320, "height": 180},
        ]}
        assert thumbnail_url(info).endswith("maxresdefault.jpg")

    def test_filename_hint_when_dimensions_missing(self):
        info = {"thumbnails": [
            {"url": "https://i.ytimg.com/vi/x/maxresdefault.jpg"},
            {"url": "https://i.ytimg.com/vi/x/hqdefault.jpg"},
        ]}
        assert thumbnail_url(info).endswith("maxresdefault.jpg")
