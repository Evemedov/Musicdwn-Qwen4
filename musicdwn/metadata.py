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
track number      ``TRACKNUMBER``             ``TRK``             ``trkn``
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


def thumbnail_url(info: dict[str, Any]) -> Optional[str]:
    """Best embeddable thumbnail URL: prefer JPEG/PNG, else the default.

    YouTube's ``thumbnails`` list is ordered by increasing quality; we take
    the last JPEG/PNG entry (usually ``maxresdefault.jpg``) and fall back to
    ``thumbnail`` (typically WebP, converted later if needed).
    """
    info = info or {}
    best: Optional[str] = None
    for thumb in info.get("thumbnails") or []:
        url = thumb.get("url") if isinstance(thumb, dict) else None
        if not url:
            continue
        lowered = url.lower()
        if lowered.endswith((".jpg", ".jpeg", ".png")):
            best = url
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
                             TPE1, TRK, WXXX)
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
        tags.add(TRK(encoding=0, text=text))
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
# Public API
# ---------------------------------------------------------------------- #
def write_track_metadata(path: Path, meta: TrackMeta,
                         cover: Optional[bytes] = None) -> None:
    """Write ``meta`` (and optional cover bytes) into ``path``; verifies.

    Raises :class:`~musicdwn.embed.EmbedError` on failure.
    """
    _metadata_writer_for(path)(path, meta, cover)
    _verify_written(path, meta, cover)
    _ffprobe_check(path)


def _verify_written(path: Path, meta: TrackMeta,
                    cover: Optional[bytes]) -> None:
    """Re-open the file and confirm the tags (and cover) are really there."""
    ext = path.suffix.lower()
    try:
        if ext in _MP3_EXTS:
            from mutagen.mp3 import MP3
            tags = MP3(path).tags
            if meta.title and not (tags and "TIT2" in tags):
                raise EmbedError(f"TIT2 missing after save: {path}")
            if cover and not (tags and tags.getall("APIC")):
                raise EmbedError(f"APIC missing after save: {path}")
            if meta.link and not (tags
                                  and tags.getall(f"WXXX:{_LINK_DESC}")):
                raise EmbedError(f"WXXX link missing after save: {path}")
        elif ext in _OGG_EXTS:
            from mutagen.oggopus import OggOpus
            tags = OggOpus(path).tags
            if meta.title and not (tags and "TITLE" in tags):
                raise EmbedError(f"TITLE missing after save: {path}")
            if cover and not (tags and "metadata_block_picture" in tags):
                raise EmbedError(
                    f"metadata_block_picture missing after save: {path}")
            if meta.link and not (tags and _LINK_VORBIS in tags):
                raise EmbedError(f"LINK missing after save: {path}")
        elif ext in _MP4_EXTS:
            from mutagen.mp4 import MP4
            tags = MP4(path).tags
            if meta.title and not (tags and "\xa9nam" in tags):
                raise EmbedError(f"©nam missing after save: {path}")
            if cover and not (tags and "covr" in tags):
                raise EmbedError(f"covr missing after save: {path}")
            if meta.link and not (tags and _LINK_MP4_KEY in tags):
                raise EmbedError(f"link atom missing after save: {path}")
        else:
            raise EmbedError(f"unsupported audio format: {ext}")
    except EmbedError:
        raise
    except Exception as exc:
        raise EmbedError(f"metadata read-back failed for {path}: {exc}") from exc


def has_basic_metadata(path: Path) -> bool:
    """Whether ``path`` already carries a title tag.  Never raises."""
    try:
        ext = path.suffix.lower()
        if ext in _MP3_EXTS:
            from mutagen.mp3 import MP3
            tags = MP3(path).tags
            return bool(tags and "TIT2" in tags)
        if ext in _OGG_EXTS:
            from mutagen.oggopus import OggOpus
            tags = OggOpus(path).tags
            return bool(tags and "TITLE" in tags)
        if ext in _MP4_EXTS:
            from mutagen.mp4 import MP4
            tags = MP4(path).tags
            return bool(tags and "\xa9nam" in tags)
    except Exception:
        pass
    return False


def has_link(path: Path) -> bool:
    """Whether ``path`` already carries the source-link tag.  Never raises."""
    try:
        ext = path.suffix.lower()
        if ext in _MP3_EXTS:
            from mutagen.mp3 import MP3
            tags = MP3(path).tags
            return bool(tags and tags.getall(f"WXXX:{_LINK_DESC}"))
        if ext in _OGG_EXTS:
            from mutagen.oggopus import OggOpus
            tags = OggOpus(path).tags
            return bool(tags and _LINK_VORBIS in tags)
        if ext in _MP4_EXTS:
            from mutagen.mp4 import MP4
            tags = MP4(path).tags
            return bool(tags and _LINK_MP4_KEY in tags)
    except Exception:
        pass
    return False


def _write_link_only(path: Path, link: str) -> None:
    """Append just the source-link tag; every other tag stays untouched."""
    ext = path.suffix.lower()
    if ext in _OGG_EXTS:
        from mutagen.oggopus import OggOpus
        audio = OggOpus(str(path))
        if audio.tags is None:
            audio.add_tags()
        audio.tags[_LINK_VORBIS] = [link]
        audio.save()
    elif ext in _MP3_EXTS:
        from mutagen.id3 import ID3NoHeaderError, WXXX
        from mutagen.mp3 import MP3
        audio = MP3(str(path))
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
        audio = MP4(str(path))
        if audio.tags is None:
            audio.tags = MP4Tags()
        audio.tags[_LINK_MP4_KEY] = [MP4FreeForm(link.encode("utf-8"))]
        audio.save()
    else:
        raise EmbedError(f"unsupported audio format for link: {ext}")
    if not has_link(path):
        raise EmbedError(f"link missing after save: {path}")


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