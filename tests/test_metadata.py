"""Tests for track metadata writing (title/artist/album/date/track + cover).

Fixtures are real audio files generated with ffmpeg (skipped when ffmpeg is
missing) and real images — no network access except one local HTTP server.
"""

import base64
import functools
import http.server
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from musicdwn.embed import EmbedError, embed_lyrics
from musicdwn.metadata import (
    TrackMeta,
    ensure_metadata,
    fetch_thumbnail,
    has_basic_metadata,
    image_size,
    meta_from_info,
    prepare_cover,
    thumbnail_url,
    write_track_metadata,
)
from musicdwn.providers.models import Lyrics, LyricsLine, LyricsType

FFMPEG = shutil.which("ffmpeg")

requires_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not installed")

# A valid 1x1 transparent PNG.
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4"
    "2mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


# ---------------------------------------------------------------------- #
# Fixtures: real media files
# ---------------------------------------------------------------------- #
def _generate(args: list[str], out: Path) -> Path:
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
         "-i", "sine=frequency=440:duration=1", *args, str(out)],
        check=True, capture_output=True)
    return out


@pytest.fixture(scope="module")
def opus_file(tmp_path_factory):
    if FFMPEG is None:
        pytest.skip("ffmpeg not installed")
    return _generate(["-c:a", "libopus"], tmp_path_factory.mktemp("m") / "t.opus")


@pytest.fixture(scope="module")
def mp3_file(tmp_path_factory):
    if FFMPEG is None:
        pytest.skip("ffmpeg not installed")
    return _generate(["-c:a", "libmp3lame"], tmp_path_factory.mktemp("m") / "t.mp3")


@pytest.fixture(scope="module")
def m4a_file(tmp_path_factory):
    if FFMPEG is None:
        pytest.skip("ffmpeg not installed")
    return _generate(["-c:a", "aac"], tmp_path_factory.mktemp("m") / "t.m4a")


@pytest.fixture
def jpeg_bytes(tmp_path):
    if FFMPEG is None:
        pytest.skip("ffmpeg not installed")
    out = tmp_path / "c.jpg"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
         "-i", "color=c=red:s=64x64", "-frames:v", "1",
         "-c:v", "mjpeg", str(out)], check=True, capture_output=True)
    return out.read_bytes()


@pytest.fixture
def webp_bytes(tmp_path):
    if FFMPEG is None:
        pytest.skip("ffmpeg not installed")
    out = tmp_path / "c.webp"
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
             "-i", "color=c=blue:s=64x64", "-frames:v", "1",
             "-c:v", "libwebp", str(out)], check=True, capture_output=True)
    except subprocess.CalledProcessError:
        pytest.skip("ffmpeg built without libwebp")
    return out.read_bytes()


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # keep pytest output clean
        pass


@pytest.fixture
def thumb_server(tmp_path):
    (tmp_path / "cover.png").write_bytes(PNG_1X1)
    handler = functools.partial(_QuietHandler, directory=str(tmp_path))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/cover.png"
    finally:
        server.shutdown()


META = TrackMeta(title="Some Song", artist="Some Artist", album="Some Album",
                 date="2022-10-27", track_number=3, track_total=12)


# ---------------------------------------------------------------------- #
# Info-dict extraction
# ---------------------------------------------------------------------- #
def test_meta_from_info_full():
    info = {
        "title": "Song (Official Video)",       # raw — normalization is separate
        "artist": ["Artist A", "Artist B"],
        "album": "The Album",
        "upload_date": "20221027",
        "playlist_index": 3,
        "playlist_count": 12,
        "thumbnail": "https://i.ytimg.com/vi_webp/x/maxresdefault.webp",
        "thumbnails": [
            {"url": "https://i.ytimg.com/vi/x/hq720.webp"},
            {"url": "https://i.ytimg.com/vi/x/maxresdefault.jpg"},
        ],
    }
    meta = meta_from_info(info)
    assert meta.title == "Song (Official Video)"
    assert meta.artist == "Artist A, Artist B"
    assert meta.album == "The Album"
    assert meta.date == "2022-10-27"
    assert meta.track_number == 3
    assert meta.track_total == 12
    # JPEG preferred over the WebP default
    assert thumbnail_url(info) == "https://i.ytimg.com/vi/x/maxresdefault.jpg"


def test_meta_from_info_fallbacks():
    # Regular YouTube entry: no artist, YTM-style string "track", no dates.
    info = {"title": "T", "uploader": "Channel Name",
            "track": "Some Title Not A Number"}
    meta = meta_from_info(info)
    assert meta.artist == "Channel Name"   # falls back to uploader
    assert meta.track_number is None       # string track is not a number
    assert meta.date is None
    assert meta.album is None
    assert thumbnail_url(info) is None
    assert meta_from_info({}) == TrackMeta()  # empty info is harmless


def test_thumbnail_url_fallback_and_none():
    webp_only = {"thumbnails": [{"url": "https://x/a.webp"}],
                 "thumbnail": "https://x/default.webp"}
    assert thumbnail_url(webp_only) == "https://x/default.webp"
    png_entry = {"thumbnails": [{"url": "https://x/a.webp"},
                                {"url": "https://x/b.png"}]}
    assert thumbnail_url(png_entry) == "https://x/b.png"


# ---------------------------------------------------------------------- #
# Image helpers
# ---------------------------------------------------------------------- #
def test_image_size_png():
    assert image_size(PNG_1X1) == (1, 1)


@requires_ffmpeg
def test_image_size_jpeg(jpeg_bytes):
    assert image_size(jpeg_bytes) == (64, 64)


@requires_ffmpeg
def test_image_size_webp(webp_bytes):
    assert image_size(webp_bytes) == (64, 64)


def test_image_size_unknown():
    assert image_size(b"nonsense") == (0, 0)
    assert image_size(b"") == (0, 0)


@requires_ffmpeg
def test_prepare_cover_passthrough(jpeg_bytes):
    assert prepare_cover(jpeg_bytes) == jpeg_bytes
    assert prepare_cover(PNG_1X1) == PNG_1X1
    assert prepare_cover(None) is None
    assert prepare_cover(b"") is None


@requires_ffmpeg
def test_prepare_cover_converts_webp(webp_bytes):
    out = prepare_cover(webp_bytes)
    assert out is not None
    assert out.startswith(b"\xff\xd8")           # JPEG magic
    assert image_size(out) == (64, 64)           # dimensions survive


# ---------------------------------------------------------------------- #
# Writers + read-back
# ---------------------------------------------------------------------- #
@requires_ffmpeg
def test_write_metadata_opus(opus_file, tmp_path):
    from mutagen.flac import Picture
    from mutagen.oggopus import OggOpus

    dest = tmp_path / "out.opus"
    shutil.copy(opus_file, dest)
    write_track_metadata(dest, META, PNG_1X1)

    tags = OggOpus(str(dest)).tags
    assert tags is not None
    assert str(tags["TITLE"][0]) == "Some Song"
    assert str(tags["ARTIST"][0]) == "Some Artist"
    assert str(tags["ALBUM"][0]) == "Some Album"
    assert str(tags["DATE"][0]) == "2022-10-27"
    assert str(tags["TRACKNUMBER"][0]) == "3"

    value = tags["metadata_block_picture"]
    raw = value[0] if isinstance(value, (list, tuple)) else value
    pic = Picture(base64.b64decode(raw))
    assert pic.type == 3                       # front cover
    assert pic.mime == "image/png"
    assert pic.data == PNG_1X1
    assert (pic.width, pic.height) == (1, 1)


@requires_ffmpeg
def test_write_metadata_mp4(m4a_file, tmp_path):
    from mutagen.mp4 import MP4, MP4Cover

    dest = tmp_path / "out.m4a"
    shutil.copy(m4a_file, dest)
    write_track_metadata(dest, META, PNG_1X1)

    tags = MP4(str(dest)).tags
    assert str(tags["\xa9nam"][0]) == "Some Song"
    assert str(tags["\xa9ART"][0]) == "Some Artist"
    assert str(tags["aART"][0]) == "Some Artist"
    assert str(tags["\xa9alb"][0]) == "Some Album"
    assert str(tags["\xa9day"][0]) == "2022"    # iTunes year convention
    assert tags["trkn"] == [(3, 12)]
    cover = tags["covr"][0]
    assert bytes(cover) == PNG_1X1
    assert cover.imageformat == MP4Cover.FORMAT_PNG


@requires_ffmpeg
def test_write_metadata_mp3(mp3_file, tmp_path):
    from mutagen.id3 import APIC
    from mutagen.mp3 import MP3

    dest = tmp_path / "out.mp3"
    shutil.copy(mp3_file, dest)
    write_track_metadata(dest, META, PNG_1X1)

    tags = MP3(str(dest)).tags
    assert str(tags["TIT2"].text[0]) == "Some Song"
    assert str(tags["TPE1"].text[0]) == "Some Artist"
    assert str(tags["TALB"].text[0]) == "Some Album"
    # mutagen maps TDRC/TYER to the file's ID3v2 version automatically
    date_frame = tags.get("TDRC") or tags.get("TYER")
    assert str(date_frame.text[0]) == "2022-10-27"
    # v2.2 TRK is auto-upgraded to TRCK in the v2.4 container
    trk = tags.get("TRCK") or tags.get("TRK")
    assert str(trk.text[0]) == "3/12"
    # ID3 dicts are keyed by frame HashKey: "APIC" is stored as "APIC:".
    apic = tags.getall("APIC")[0]
    assert isinstance(apic, APIC)
    assert apic.mime == "image/png"
    assert apic.type == 3
    assert apic.data == PNG_1X1
    # pre-existing ffmpeg frames (TSSE) must survive
    assert "TSSE" in tags


@requires_ffmpeg
def test_write_metadata_replaces_previous(tmp_path, opus_file):
    from mutagen.oggopus import OggOpus

    dest = tmp_path / "out.opus"
    shutil.copy(opus_file, dest)
    write_track_metadata(dest, TrackMeta(title="First", artist="A"))
    write_track_metadata(dest, TrackMeta(title="Second", artist="B"))
    tags = OggOpus(str(dest)).tags
    titles = tags["TITLE"]
    assert len(titles) == 1 and str(titles[0]) == "Second"


def test_write_metadata_unsupported_extension(tmp_path):
    with pytest.raises(EmbedError):
        write_track_metadata(tmp_path / "x.flac", META)


# ---------------------------------------------------------------------- #
# ensure_metadata: backfill / overwrite / cover fetch
# ---------------------------------------------------------------------- #
@requires_ffmpeg
def test_ensure_metadata_backfill(tmp_path, opus_file):
    dest = tmp_path / "out.opus"
    shutil.copy(opus_file, dest)
    info = {"title": "T", "artist": "A", "album": "Al",
            "upload_date": "20210101"}

    assert has_basic_metadata(dest) is False     # ffmpeg wrote none
    assert ensure_metadata(dest, info) is True   # first run writes
    assert has_basic_metadata(dest) is True
    assert ensure_metadata(dest, info) is False  # second run: already tagged

    info2 = dict(info, title="New Title")
    assert ensure_metadata(dest, info2) is False          # no overwrite
    assert ensure_metadata(dest, info2, overwrite=True) is True
    from mutagen.oggopus import OggOpus
    tags = OggOpus(str(dest)).tags
    assert str(tags["TITLE"][0]) == "New Title"


@requires_ffmpeg
def test_ensure_metadata_empty_info(tmp_path, opus_file):
    dest = tmp_path / "out.opus"
    shutil.copy(opus_file, dest)
    assert ensure_metadata(dest, {}) is False
    assert ensure_metadata(dest, None) is False


@requires_ffmpeg
def test_ensure_metadata_fetches_cover(tmp_path, opus_file, thumb_server):
    from mutagen.oggopus import OggOpus

    dest = tmp_path / "out.opus"
    shutil.copy(opus_file, dest)
    info = {"title": "T", "artist": "A", "thumbnail": thumb_server}
    assert ensure_metadata(dest, info) is True
    tags = OggOpus(str(dest)).tags
    assert "metadata_block_picture" in tags


def test_fetch_thumbnail_unreachable():
    # Port 9 (discard) on localhost: connection refused, handled gracefully.
    assert fetch_thumbnail("http://127.0.0.1:9/cover.png") is None
    assert fetch_thumbnail(None) is None
    assert fetch_thumbnail("") is None


# ---------------------------------------------------------------------- #
# Metadata + lyrics coexistence (the combined write path)
# ---------------------------------------------------------------------- #
SYNCED = Lyrics(type=LyricsType.SYNCED, provider="test", lines=[
    LyricsLine(start=1.0, text="first line"),
    LyricsLine(start=2.5, text="second line"),
])


@requires_ffmpeg
def test_metadata_and_lyrics_opus(tmp_path, opus_file):
    from mutagen.oggopus import OggOpus

    dest = tmp_path / "out.opus"
    shutil.copy(opus_file, dest)
    write_track_metadata(dest, META, PNG_1X1)
    assert embed_lyrics(dest, SYNCED, "metadata") is None

    tags = OggOpus(str(dest)).tags
    assert str(tags["TITLE"][0]) == "Some Song"        # metadata survived
    assert "metadata_block_picture" in tags
    # (all lyric types share the single "LYRICS" tag now)
    assert "LYRICS" in tags                            # lyrics added
    assert "[00:01.00]first line" in str(tags["LYRICS"][0])


@requires_ffmpeg
def test_metadata_and_lyrics_mp3(tmp_path, mp3_file):
    from mutagen.id3 import USLT
    from mutagen.mp3 import MP3

    dest = tmp_path / "out.mp3"
    shutil.copy(mp3_file, dest)
    write_track_metadata(dest, META, PNG_1X1)
    embed_lyrics(dest, SYNCED, "metadata")

    tags = MP3(str(dest)).tags
    assert str(tags["TIT2"].text[0]) == "Some Song"
    assert tags.getall("APIC")
    uslt = tags.getall("USLT")
    assert uslt and isinstance(uslt[0], USLT)
    assert "first line" in str(uslt[0].text)


@requires_ffmpeg
def test_embed_mp3_replaces_previous_frames(tmp_path, mp3_file):
    """Regression: ID3 dicts are keyed by HashKey (``USLT:desc:lang``), so a
    naive ``"USLT" in tags`` check never removes old frames."""
    from mutagen.mp3 import MP3

    dest = tmp_path / "out.mp3"
    shutil.copy(mp3_file, dest)
    for _ in range(3):
        embed_lyrics(dest, SYNCED, "metadata")
    tags = MP3(str(dest)).tags
    assert len(tags.getall("USLT")) == 1


@requires_ffmpeg
def test_metadata_and_lyrics_m4a(tmp_path, m4a_file):
    from mutagen.mp4 import MP4

    dest = tmp_path / "out.m4a"
    shutil.copy(m4a_file, dest)
    write_track_metadata(dest, META, PNG_1X1)
    embed_lyrics(dest, SYNCED, "metadata")

    tags = MP4(str(dest)).tags
    assert str(tags["\xa9nam"][0]) == "Some Song"
    assert "covr" in tags
    key = "----:com.apple.iTunes:LYRICS"
    assert key in tags
    assert bytes(tags[key][0]).decode() == "[00:01.00]first line\n[00:02.50]second line"