"""Track metadata writing: title/artist/album/date/track number + cover art
+ source link.

yt-dlp downloads the audio but writes no descriptive tag fields — ffmpeg
only stamps ``encoder``/``language`` — so files would otherwise arrive bare.
This module writes the standard tag set after every download:

================  ==========================  ==================  ======================
field             opus (Vorbis comment)       mp3 (ID3v2)         m4a (iTunes atoms)
================  ==========================  ==================  ======================
title             ``TITLE``                   ``TIT2``            ``©nam``
artist            ``ARTIST``                  ``TPE1``            ``©ART`` + ``aART``
album             ``ALBUM``                   ``TALB``            ``©alb``
date              ``DATE``                    ``TDRC``            ``©day`` (year)
track number      ``TRACKNUMBER``             ``TRCK``            ``trkn``
cover art         ``metadata_block_picture``  ``APIC``            ``covr``
source link       ``LINK``                    ``WXXX`` (desc      ``----:com.apple.iTunes:LINK``
                                      "LINK")
================  ==========================  ==================  ======================

Cover art is embedded as JPEG or PNG; sources that are neither (YouTube
serves WebP thumbnails) are converted with ffmpeg.  Without ffmpeg the cover
is skipped with a warning — the text tags are always written.

Basic tags are written for **every** downloaded file regardless of
``--embed-mode`` (lyrics embedding stays mode-dependent).  Files skipped as
already-downloaded are *backfilled* only when they lack a title tag; tagged
files still get a missing ``LINK`` tag appended, so re-runs enrich older
files without rewriting their other tags.

Every write is verified by re-opening the file (mutagen) plus an ffprobe
container check.
"""

from __future__ import annotations

import base64
import logging
import os
import shutil
import struct
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import httpx

# Reuse the container extension sets and the ffprobe check from embed.py so
# both modules stay in lockstep about which formats exist.
from .embed import EmbedError, _MP3_EXTS, _MP4_EXTS, _OGG_EXTS, _ffprobe_check

log = logging.getLogger(__name__)

_JPEG_MAGIC = b"\xff\xd8"
_PNG_MAGIC = b"\x89PNG"

_THUMB_TIMEOUT = 20.0

# Source-link tag names per container (the user-visible name is "link").
_LINK_VORBIS = "LINK"
_LINK_DESC = "LINK"                        # mp3 WXXX frame description
_LINK_MP4_KEY = "----:com.apple.iTunes:LINK"


@dataclass
class TrackMeta:
    """The descriptive tag fields we write (raw values, not normalized)."""

    title: str = ""
    artist: str = ""
    album: Optional[str] = None
    date: Optional[str] = None  # ISO ``yyyy-mm-dd`` when known
    track_number: Optional[int] = None
    track_total: Optional[int] = None
    link: Optional[str] = None   # source URL of the track


# ---------------------------------------------------------------------- #
# Extraction from a yt-dlp info dict
# ---------------------------------------------------------------------- #
def _joined(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value if v)
    return str(value) if value else ""


def meta_from_info(info: dict[str, Any]) -> TrackMeta:
    """Pull the tag fields out of a (fully processed) yt-dlp info dict.

    Values are the *raw* ones — normalization is only for lyrics search.
    ``artist`` falls back to the uploader/channel when YouTube exposes no
    artist metadata (regular YouTube playlist entries).  ``track`` is only
    used as a track number when it parses as an integer; YTM often puts the
    title there, which we ignore.
    """
    info = info or {}
    title = str(info.get("title") or "")
    artist = _joined(info.get("artist") or info.get("artists")
                     or info.get("uploader") or info.get("channel"))
    album = str(info.get("album") or "") or None

    date: Optional[str] = None
    upload = info.get("upload_date")
    if isinstance(upload, str) and len(upload) == 8 and upload.isdigit():
        date = f"{upload[0:4]}-{upload[4:6]}-{upload[6:8]}"

    track_number: Optional[int] = None
    playlist_index = info.get("playlist_index")
    if isinstance(playlist_index, int):
        track_number = playlist_index
    else:
        raw_track = info.get("track")
        if raw_track is not None:
            try:
                track_number = int(str(raw_track).split("/")[0].strip())
            except (TypeError, ValueError):
                pass  # YTM stores the title here — not a number

    track_total: Optional[int] = None
    playlist_count = info.get("playlist_count")
    if isinstance(playlist_count, int):
        track_total = playlist_count

    link = str(info.get("webpage_url") or "") or None

    return TrackMeta(title=title, artist=artist, album=album, date=date,
                     track_number=track_number, track_total=track_total,
                     link=link)


def _thumbnail_hint(url: str) -> int:
    """Fallback resolution hint from common YouTube thumbnail filenames."""
    name = url.split("?", 1)[0].rsplit("/", 1)[-1].lower()
    for token, rank in (
        ("maxresdefault", 1000),
        ("maxres", 950),
        ("hq720", 900),
        ("sddefault", 700),
        ("hqdefault", 500),
        ("mqdefault", 300),
        ("default", 100),
    ):
        if token in name:
            return rank
    return 0


def thumbnail_url(info: dict[str, Any]) -> Optional[str]:
    """Highest-resolution embeddable thumbnail URL.

    Prefers JPEG/PNG entries; resolution is compared using the thumbnail's
    reported width/height when available, otherwise a known YouTube filename
    hint, then list order.  Falls back to ``thumbnail`` (typically WebP,
    converted later if needed) when no embeddable entry exists.
    """
    info = info or {}
    best: Optional[str] = None
    best_score: tuple[int, int, int] = (-1, -1, -1)
    for index, thumb in enumerate(info.get("thumbnails") or []):
        if not isinstance(thumb, dict):
            continue
        url = thumb.get("url")
        if not isinstance(url, str) or not url:
            continue
        lowered = url.split("?", 1)[0].lower()
        if not lowered.endswith((".jpg", ".jpeg", ".png")):
            continue
        area = 0
        try:
            width = int(thumb.get("width") or 0)
            height = int(thumb.get("height") or 0)
            if width > 0 and height > 0:
                area = width * height
        except (TypeError, ValueError):
            area = 0
        score = (area, _thumbnail_hint(lowered), index)
        if score > best_score:
            best = url
            best_score = score
    if best:
        return best
    return info.get("thumbnail") or None


# ---------------------------------------------------------------------- #
# Thumbnail fetching & normalization
# ---------------------------------------------------------------------- #
def fetch_thumbnail(url: Optional[str],
                    timeout: float = _THUMB_TIMEOUT) -> Optional[bytes]:
    """Download thumbnail bytes; ``None`` on any failure (never raises)."""
    if not url:
        return None
    from . import __version__
    try:
        resp = httpx.get(
            url, timeout=timeout, follow_redirects=True,
            headers={"User-Agent": f"musicdwn/{__version__}"})
        resp.raise_for_status()
        return resp.content or None
    except Exception as exc:
        log.warning("thumbnail fetch failed (%s): %s", url, exc)
        return None


def image_size(data: bytes) -> tuple[int, int]:
    """Best-effort ``(width, height)`` for PNG/JPEG/WebP; ``(0, 0)`` if unknown."""
    try:
        if data.startswith(_PNG_MAGIC) and len(data) >= 24:
            width, height = struct.unpack(">II", data[16:24])
            return int(width), int(height)
        if data.startswith(_JPEG_MAGIC):
            return _jpeg_size(data)
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return _webp_size(data)
    except Exception:  # pragma: no cover - defensive
        pass
    return 0, 0


def _jpeg_size(data: bytes) -> tuple[int, int]:
    """Scan JPEG markers for the first SOFn segment."""
    i, n = 2, len(data)
    while i + 9 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3):  # SOF0..SOF3 (baseline/etc.)
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return int(width), int(height)
        if marker == 0xFF:  # fill byte
            i += 1
            continue
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:  # standalone markers
            i += 2
            continue
        seg_len = struct.unpack(">H", data[i + 2:i + 4])[0]
        i += 2 + seg_len
    return 0, 0


def _webp_size(data: bytes) -> tuple[int, int]:
    """Parse WebP chunk headers (VP8X extended, VP8 lossy, VP8L lossless)."""
    i, n = 12, len(data)
    while i + 8 <= n:
        fourcc = data[i:i + 4]
        size = struct.unpack("<I", data[i + 4:i + 8])[0]
        payload = data[i + 8:i + 8 + size]
        if fourcc == b"VP8X" and len(payload) >= 10:
            width = int.from_bytes(payload[4:7], "little") + 1
            height = int.from_bytes(payload[7:10], "little") + 1
            return width, height
        if fourcc == b"VP8 " and len(payload) >= 10:
            width = int.from_bytes(payload[6:8], "little") & 0x3FFF
            height = int.from_bytes(payload[8:10], "little") & 0x3FFF
            return width, height
        if fourcc == b"VP8L" and len(payload) >= 5 and payload[0] == 0x2F:
            bits = int.from_bytes(payload[1:5], "little")
            width = (bits & 0x3FFF) + 1
            height = ((bits >> 14) & 0x3FFF) + 1
            return width, height
        i += 8 + size + (size & 1)  # chunks are padded to even size
    return 0, 0


def prepare_cover(data: Optional[bytes]) -> Optional[bytes]:
    """Normalize cover bytes to JPEG/PNG; ``None`` when impossible.

    JPEG/PNG pass through unchanged.  Anything else (WebP from YouTube) is
    converted to JPEG with ffmpeg; without ffmpeg (or on conversion failure)
    the cover is skipped — text tags are unaffected.
    """
    if not data:
        return None
    if data.startswith(_JPEG_MAGIC) or data.startswith(_PNG_MAGIC):
        return data
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        log.warning("ffmpeg not available; cannot convert thumbnail for embedding")
        return None
    with tempfile.TemporaryDirectory() as tmp:
        is_webp = data[:4] == b"RIFF" and data[8:12] == b"WEBP"
        src = Path(tmp) / ("in.webp" if is_webp else "in.img")
        src.write_bytes(data)
        dst = Path(tmp) / "cover.jpg"
        try:
            subprocess.run(
                [ffmpeg, "-y", "-v", "error", "-i", str(src),
                 "-frames:v", "1", "-c:v", "mjpeg", "-q:v", "3", str(dst)],
                check=True, capture_output=True, timeout=60)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired,
                OSError) as exc:
            log.warning("thumbnail conversion failed: %s", exc)
            return None
        out = dst.read_bytes() if dst.exists() else b""
    return out or None


def _sniff_mime(data: bytes) -> str:
    if data.startswith(_PNG_MAGIC):
        return "image/png"
    return "image/jpeg"


# ---------------------------------------------------------------------- #
# Container writers
# ---------------------------------------------------------------------- #
def _write_mp3(path: Path, meta: TrackMeta, cover: Optional[bytes]) -> None:
    from mutagen.id3 import (APIC, ID3NoHeaderError, TALB, TDRC, TIT2,
                             TPE1, TRCK, WXXX)
    from mutagen.mp3 import MP3

    try:
        audio = MP3(path)
    except Exception as exc:
        raise EmbedError(f"cannot read mp3 {path}: {exc}") from exc
    try:
        tags = audio.tags
    except ID3NoHeaderError:
        tags = None
    if tags is None:
        audio.add_tags()
        tags = audio.tags
    assert tags is not None
    # delall matches frames by HashKey prefix, so it also catches "APIC:"
    # (ID3 dicts are keyed by HashKey, not by frame id).
    for frame in ("TIT2", "TPE1", "TALB", "TDRC", "TYER", "TRK", "TRCK",
                  "TPOS", "APIC"):
        tags.delall(frame)
    for key in list(tags.keys()):
        if key.startswith(f"WXXX:{_LINK_DESC}"):
            del tags[key]
    if meta.title:
        tags.add(TIT2(encoding=3, text=meta.title))
    if meta.artist:
        tags.add(TPE1(encoding=3, text=meta.artist))
    if meta.album:
        tags.add(TALB(encoding=3, text=meta.album))
    if meta.date:
        tags.add(TDRC(encoding=3, text=meta.date))
    if meta.track_number:
        text = (f"{meta.track_number}/{meta.track_total}"
                if meta.track_total else str(meta.track_number))
        tags.add(TRCK(encoding=3, text=text))
    if meta.link:
        tags.add(WXXX(encoding=3, desc=_LINK_DESC, url=meta.link))
    if cover:
        tags.add(APIC(encoding=3, mime=_sniff_mime(cover), type=3,
                      desc="", data=cover))
    audio.save()


def _write_ogg(path: Path, meta: TrackMeta, cover: Optional[bytes]) -> None:
    from mutagen.flac import Picture
    from mutagen.oggopus import OggOpus

    try:
        audio = OggOpus(path)
    except Exception as exc:
        raise EmbedError(f"cannot read opus file {path}: {exc}") from exc
    if audio.tags is None:
        audio.add_tags()
    tags = audio.tags
    for key in ("TITLE", "ARTIST", "ALBUM", "DATE", "TRACKNUMBER",
                "metadata_block_picture", _LINK_VORBIS):
        if key in tags:
            del tags[key]
    if meta.title:
        tags["TITLE"] = [meta.title]
    if meta.artist:
        tags["ARTIST"] = [meta.artist]
    if meta.album:
        tags["ALBUM"] = [meta.album]
    if meta.date:
        tags["DATE"] = [meta.date]
    if meta.track_number:
        tags["TRACKNUMBER"] = [str(meta.track_number)]
    if meta.link:
        tags[_LINK_VORBIS] = [meta.link]
    if cover:
        width, height = image_size(cover)
        pic = Picture()
        pic.type = 3          # front cover
        pic.mime = _sniff_mime(cover)
        pic.desc = ""
        pic.width = width
        pic.height = height
        pic.depth = 24
        pic.colors = 0
        pic.data = cover
        tags["metadata_block_picture"] = [
            base64.b64encode(pic.write()).decode("ascii")]
    audio.save()


def _write_mp4(path: Path, meta: TrackMeta, cover: Optional[bytes]) -> None:
    from mutagen.mp4 import MP4, MP4Cover, MP4Tags

    try:
        audio = MP4(path)
    except Exception as exc:
        raise EmbedError(f"cannot read m4a {path}: {exc}") from exc
    if audio.tags is None:
        audio.tags = MP4Tags()
    tags = audio.tags
    for key in ("\xa9nam", "\xa9ART", "aART", "\xa9alb", "\xa9day",
                "trkn", "covr"):
        if key in tags:
            del tags[key]
    for key in list(tags.keys()):
        if key.startswith(_LINK_MP4_KEY):
            del tags[key]
    if meta.title:
        tags["\xa9nam"] = [meta.title]
    if meta.artist:
        tags["\xa9ART"] = [meta.artist]
        tags["aART"] = [meta.artist]
    if meta.album:
        tags["\xa9alb"] = [meta.album]
    if meta.date:
        tags["\xa9day"] = [meta.date[:4]]  # iTunes convention: year only
    if meta.track_number:
        tags["trkn"] = [(meta.track_number, meta.track_total or 0)]
    if meta.link:
        from mutagen.mp4 import MP4FreeForm
        tags[_LINK_MP4_KEY] = [MP4FreeForm(meta.link.encode("utf-8"))]
    if cover:
        # mutagen does not sniff the payload — pick the atom type by magic.
        from mutagen.mp4 import MP4Cover
        fmt = (MP4Cover.FORMAT_PNG if cover.startswith(b"\x89PNG")
               else MP4Cover.FORMAT_JPEG)
        tags["covr"] = [MP4Cover(cover, imageformat=fmt)]
    audio.save()


def _metadata_writer_for(path: Path):
    ext = path.suffix.lower()
    if ext in _MP3_EXTS:
        return _write_mp3
    if ext in _OGG_EXTS:
        return _write_ogg
    if ext in _MP4_EXTS:
        return _write_mp4
    raise EmbedError(f"unsupported audio format for metadata: {ext}")


# ---------------------------------------------------------------------- #
# Atomic file replacement + verification
# ---------------------------------------------------------------------- #
def _run_atomic(path: Path, operation) -> None:
    """Run a tagging operation on a temporary copy, then replace atomically."""
    tmp_path: Optional[Path] = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=path.parent, prefix=f".{path.name}.", suffix=path.suffix)
        os.close(fd)
        tmp_path = Path(tmp_name)
        shutil.copy2(path, tmp_path)
        operation(tmp_path)
        os.replace(tmp_path, path)
        tmp_path = None
    except EmbedError:
        raise
    except Exception as exc:
        raise EmbedError(f"cannot update metadata for {path}: {exc}") from exc
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


# ---------------------------------------------------------------------- #
# Public API
# ---------------------------------------------------------------------- #
def write_track_metadata(path: Path, meta: TrackMeta,
                         cover: Optional[bytes] = None) -> None:
    """Write ``meta`` (and optional cover bytes) into ``path``; verifies.

    The write happens on a temporary copy that replaces the original only
    after verification succeeds, so a failed save cannot leave partial tags.
    Raises :class:`~musicdwn.embed.EmbedError` on failure.
    """
    writer = _metadata_writer_for(path)

    def operation(tmp: Path) -> None:
        writer(tmp, meta, cover)
        _verify_written(tmp, meta, cover)
        _ffprobe_check(tmp)

    _run_atomic(path, operation)


def _expect(actual: Any, expected: str, label: str, path: Path) -> None:
    value = "" if actual is None else str(actual)
    if value != expected:
        raise EmbedError(
            f"{label} verification failed for {path}: "
            f"expected {expected!r}, got {value!r}")


def _verify_written(path: Path, meta: TrackMeta,
                    cover: Optional[bytes]) -> None:
    """Re-open the file and confirm every expected tag value is present."""
    ext = path.suffix.lower()
    try:
        if ext in _MP3_EXTS:
            from mutagen.id3 import TXXX, USLT, WXXX
            from mutagen.mp3 import MP3
            tags = MP3(path).tags

            def _text(frame_id: str) -> Optional[str]:
                if tags is None:
                    return None
                frames = tags.getall(frame_id)
                if not frames:
                    return None
                text = getattr(frames[0], "text", None)
                if isinstance(text, (list, tuple)):
                    return str(text[0]) if text else None
                return str(text) if text is not None else None

            _expect(_text("TIT2"), meta.title or "", "TIT2", path)
            _expect(_text("TPE1"), meta.artist or "", "TPE1", path)
            _expect(_text("TALB"), meta.album or "", "TALB", path)
            date_value = _text("TDRC") or _text("TYER")
            _expect(date_value, meta.date or "", "TDRC", path)
            expected_track = (
                f"{meta.track_number}/{meta.track_total}"
                if meta.track_number and meta.track_total
                else str(meta.track_number) if meta.track_number else ""
            )
            track_value = _text("TRCK") or _text("TRK")
            _expect(track_value, expected_track, "TRCK", path)
            link_value: Optional[str] = None
            if tags is not None:
                for frame in tags.getall("WXXX"):
                    if isinstance(frame, WXXX) and frame.desc == _LINK_DESC:
                        link_value = str(frame.url)
                        break
            _expect(link_value, meta.link or "", "WXXX link", path)
            if cover:
                apics = tags.getall("APIC") if tags is not None else []
                if not any(bytes(apic.data) == cover for apic in apics):
                    raise EmbedError(f"APIC cover verification failed: {path}")
            elif tags is not None and tags.getall("APIC"):
                raise EmbedError(f"unexpected APIC frame left after save: {path}")
            # Keep imports referenced for lint clarity (frames handled above).
            _ = TXXX, USLT
        elif ext in _OGG_EXTS:
            from mutagen.flac import Picture
            from mutagen.oggopus import OggOpus
            tags = OggOpus(path).tags or {}

            def _ogg_text(key: str) -> Optional[str]:
                value = tags.get(key)
                if isinstance(value, (list, tuple)):
                    return str(value[0]) if value else None
                return str(value) if value is not None else None

            _expect(_ogg_text("TITLE"), meta.title or "", "TITLE", path)
            _expect(_ogg_text("ARTIST"), meta.artist or "", "ARTIST", path)
            _expect(_ogg_text("ALBUM"), meta.album or "", "ALBUM", path)
            _expect(_ogg_text("DATE"), meta.date or "", "DATE", path)
            expected_track = str(meta.track_number) if meta.track_number else ""
            _expect(_ogg_text("TRACKNUMBER"), expected_track, "TRACKNUMBER",
                    path)
            _expect(_ogg_text(_LINK_VORBIS), meta.link or "", "LINK", path)
            pictures = tags.get("metadata_block_picture")
            if cover:
                if not pictures:
                    raise EmbedError(
                        f"metadata_block_picture missing after save: {path}")
                raw = pictures[0] if isinstance(pictures, (list, tuple)) else pictures
                pic = Picture(base64.b64decode(raw))
                if pic.data != cover:
                    raise EmbedError(
                        f"metadata_block_picture data mismatch: {path}")
            elif pictures:
                raise EmbedError(
                    f"unexpected metadata_block_picture left after save: {path}")
        elif ext in _MP4_EXTS:
            from mutagen.mp4 import MP4
            tags = MP4(path).tags or {}

            def _mp4_text(key: str) -> Optional[str]:
                value = tags.get(key)
                if isinstance(value, (list, tuple)):
                    return str(value[0]) if value else None
                return str(value) if value is not None else None

            _expect(_mp4_text("\xa9nam"), meta.title or "", "©nam", path)
            _expect(_mp4_text("\xa9ART"), meta.artist or "", "©ART", path)
            _expect(_mp4_text("aART"), meta.artist or "", "aART", path)
            _expect(_mp4_text("\xa9alb"), meta.album or "", "©alb", path)
            expected_year = meta.date[:4] if meta.date else ""
            _expect(_mp4_text("\xa9day"), expected_year, "©day", path)
            trkn = tags.get("trkn")
            expected_trkn = (
                (meta.track_number, meta.track_total or 0)
                if meta.track_number else None
            )
            actual_trkn = None
            if isinstance(trkn, (list, tuple)) and trkn:
                actual_trkn = tuple(trkn[0]) if isinstance(
                    trkn[0], (list, tuple)) else trkn[0]
            if actual_trkn != expected_trkn:
                raise EmbedError(
                    f"trkn verification failed for {path}: expected "
                    f"{expected_trkn!r}, got {actual_trkn!r}")
            link_atoms = tags.get(_LINK_MP4_KEY)
            actual_link = None
            if isinstance(link_atoms, (list, tuple)) and link_atoms:
                actual_link = bytes(link_atoms[0]).decode("utf-8", "replace")
            _expect(actual_link, meta.link or "", "LINK atom", path)
            covr = tags.get("covr")
            if cover:
                if not covr or bytes(covr[0]) != cover:
                    raise EmbedError(f"covr verification failed: {path}")
            elif covr:
                raise EmbedError(f"unexpected covr atom left after save: {path}")
        else:
            raise EmbedError(f"unsupported audio format: {ext}")
    except EmbedError:
        raise
    except Exception as exc:
        raise EmbedError(f"metadata read-back failed for {path}: {exc}") from exc


def _read_title(path: Path) -> Optional[str]:
    ext = path.suffix.lower()
    if ext in _MP3_EXTS:
        from mutagen.mp3 import MP3
        tags = MP3(path).tags
        if tags is None:
            return None
        frames = tags.getall("TIT2")
        if not frames:
            return None
        text = getattr(frames[0], "text", None)
        if isinstance(text, (list, tuple)):
            return str(text[0]) if text else None
        return str(text) if text is not None else None
    if ext in _OGG_EXTS:
        from mutagen.oggopus import OggOpus
        tags = OggOpus(path).tags
        if not tags or "TITLE" not in tags:
            return None
        value = tags["TITLE"]
        if isinstance(value, (list, tuple)):
            return str(value[0]) if value else None
        return str(value)
    if ext in _MP4_EXTS:
        from mutagen.mp4 import MP4
        tags = MP4(path).tags
        if not tags or "\xa9nam" not in tags:
            return None
        value = tags["\xa9nam"]
        if isinstance(value, (list, tuple)):
            return str(value[0]) if value else None
        return str(value)
    return None


def has_basic_metadata(path: Path) -> bool:
    """Whether ``path`` already carries a non-empty title tag. Never raises."""
    try:
        title = _read_title(path)
        return bool(title and title.strip())
    except Exception:
        return False


def _read_link(path: Path) -> Optional[str]:
    ext = path.suffix.lower()
    if ext in _MP3_EXTS:
        from mutagen.id3 import WXXX
        from mutagen.mp3 import MP3
        tags = MP3(path).tags
        if tags is None:
            return None
        for frame in tags.getall("WXXX"):
            if isinstance(frame, WXXX) and frame.desc == _LINK_DESC:
                url = str(frame.url or "")
                return url or None
        return None
    if ext in _OGG_EXTS:
        from mutagen.oggopus import OggOpus
        tags = OggOpus(path).tags
        if not tags or _LINK_VORBIS not in tags:
            return None
        value = tags[_LINK_VORBIS]
        if isinstance(value, (list, tuple)):
            return str(value[0]) if value else None
        return str(value)
    if ext in _MP4_EXTS:
        from mutagen.mp4 import MP4
        tags = MP4(path).tags
        if not tags or _LINK_MP4_KEY not in tags:
            return None
        value = tags[_LINK_MP4_KEY]
        if isinstance(value, (list, tuple)) and value:
            return bytes(value[0]).decode("utf-8", "replace")
        return str(value)
    return None


def has_link(path: Path) -> bool:
    """Whether ``path`` already carries a non-empty source-link tag."""
    try:
        return bool(_read_link(path))
    except Exception:
        return False


def _write_link_only(path: Path, link: str) -> None:
    """Append just the source-link tag; every other tag stays untouched."""
    ext = path.suffix.lower()

    def operation(tmp: Path) -> None:
        if ext in _OGG_EXTS:
            from mutagen.oggopus import OggOpus
            audio = OggOpus(str(tmp))
            if audio.tags is None:
                audio.add_tags()
            audio.tags[_LINK_VORBIS] = [link]
            audio.save()
        elif ext in _MP3_EXTS:
            from mutagen.id3 import ID3NoHeaderError, WXXX
            from mutagen.mp3 import MP3
            audio = MP3(str(tmp))
            try:
                tags = audio.tags
            except ID3NoHeaderError:
                tags = None
            if tags is None:
                audio.add_tags()
                tags = audio.tags
            tags.add(WXXX(encoding=3, desc=_LINK_DESC, url=link))
            audio.save()
        elif ext in _MP4_EXTS:
            from mutagen.mp4 import MP4, MP4FreeForm, MP4Tags
            audio = MP4(str(tmp))
            if audio.tags is None:
                audio.tags = MP4Tags()
            audio.tags[_LINK_MP4_KEY] = [MP4FreeForm(link.encode("utf-8"))]
            audio.save()
        else:
            raise EmbedError(f"unsupported audio format for link: {ext}")
        actual = _read_link(tmp)
        if actual != link:
            raise EmbedError(
                f"link missing after save: {path} (got {actual!r})")
        _ffprobe_check(tmp)

    _run_atomic(path, operation)


def ensure_metadata(path: Path, info: dict[str, Any], *,
                    overwrite: bool = False) -> bool:
    """Write standard tags + cover art + source link into ``path``.

    ``overwrite=True`` always rewrites (fresh downloads); ``False`` only
    fills files that lack a title tag (backfill for skipped/older files) —
    already-tagged files still get a missing link tag appended.
    Never raises — failures are logged and reported as ``False``.
    """
    try:
        meta = meta_from_info(info)
        if not meta.title and not meta.artist:
            log.debug("no metadata available for %s", path)
            return False
        if not overwrite and has_basic_metadata(path):
            # Already tagged: append the source link when it is missing.
            if meta.link and not has_link(path):
                _write_link_only(path, meta.link)
                log.debug("source link added to %s", path)
                return True
            return False
        cover: Optional[bytes] = None
        url = thumbnail_url(info)
        if url:
            data = fetch_thumbnail(url)
            if data:
                cover = prepare_cover(data)
                if cover is None:
                    log.warning("no embeddable cover for %s", path.name)
        write_track_metadata(path, meta, cover)
        log.debug("metadata written to %s", path)
        return True
    except EmbedError as exc:
        log.warning("metadata embedding failed for %s: %s", path, exc)
        return False
    except Exception as exc:  # pragma: no cover - defensive
        log.warning("unexpected metadata error for %s: %s", path, exc)
        return False