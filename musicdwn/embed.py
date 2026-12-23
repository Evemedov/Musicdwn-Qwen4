"""Lyrics embedding into audio files (metadata or sidecar) with validation.

Tag scheme
----------
All lyric types share a single ``LYRICS`` tag; the payload itself
distinguishes the type (enhanced LRC with word timestamps for word-synced,
timestamped LRC for line-synced, raw text for plain):

=================  ==========================  ===============================
container          tag                         notes
=================  ==========================  ===============================
opus/ogg (Vorbis)  ``LYRICS``                  Vorbis comment
mp3 (ID3)          ``USLT`` (plain/synced) or  desc ``LYRICS`` / ``LYRICS``
                   ``TXXX:LYRICS`` (word)
m4a (iTunes)       ``----:com.apple.iTunes:LYRICS`` freeform atom (UTF-8)
=================  ==========================  ===============================

Attribution (``LYRICS_SOURCE``) is written in metadata mode **only** when the
lyrics carry attribution (e.g. Unison sheets, whose license requires credit);
the value is rendered by ``render_attribution`` (single format, no per-container
drift) and read back exactly after writing:

=================  ==========================  ===============================
container          tag                         notes
=================  ==========================  ===============================
opus/ogg (Vorbis)  ``LYRICS_SOURCE``           Vorbis comment
mp3 (ID3)          ``TXXX:LYRICS_SOURCE``      text frame (desc ``LYRICS_SOURCE``,
                                                not ``WXXX`` — it is text, not a URL)
m4a (iTunes)       ``----:com.apple.iTunes:LYRICS_SOURCE`` freeform atom (UTF-8)
=================  ==========================  ===============================

A pre-existing ``LYRICS_SOURCE`` is always removed before writing, so a
re-embed without attribution cleanly removes a stale tag.  Sidecar mode never
touches tags (no ``LYRICS_SOURCE`` there), and ``LYRICS_SOURCE`` alone never
counts as lyrics for skip/backfill purposes.

Legacy names (``SYNCEDLYRICS``, ``LYRICS_WORD``) from older versions are
recognised on read-back and removed when a file is re-embedded.

``sidecar`` mode writes ``.lrc`` (synced/word) or ``.txt`` (plain) next to
the audio file without touching tags.

After writing, every file is re-opened and read back (mutagen for tags,
sidecar content check, plus ffprobe for container integrity) before the run
is considered successful.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from .providers.models import Lyrics, LyricsType, render_attribution

log = logging.getLogger(__name__)

TAG_PLAIN = "LYRICS"
TAG_SYNCED = "LYRICS"
TAG_WORD = "LYRICS"
#: Attribution tag for embedded lyrics (PROGRESS.md decision D4/D6).
TAG_SOURCE = "LYRICS_SOURCE"

# Legacy tag names from before everything was unified into "LYRICS".  They
# are still recognised on read-back (so files written by older versions keep
# reporting their lyrics) and removed when a file is re-embedded.
_LEGACY_TAG_WORD = "LYRICS_WORD"
_LEGACY_TAG_SYNCED = "SYNCEDLYRICS"

_OGG_EXTS = {".opus", ".ogg", ".oga"}
_MP4_EXTS = {".m4a", ".mp4", ".aac", ".m4b"}
_MP3_EXTS = {".mp3"}

#: Extended attribute marking a sidecar written by musicdwn (used so an
#: unrelated .txt file next to the audio is not mistaken for lyrics).
_SIDECAR_XATTR = "user.musicdwn.sidecar"


class EmbedError(RuntimeError):
    """Raised when lyrics cannot be embedded or fail validation."""


def _render(lyrics: Lyrics) -> str:
    """Tag payload for the lyrics type: enhanced LRC for word, LRC/plain else."""
    if lyrics.type == LyricsType.WORD:
        return lyrics.to_lrc()  # enhanced LRC with nested word timestamps
    if lyrics.type == LyricsType.SYNCED:
        return lyrics.to_lrc()
    return lyrics.to_plain()


def _tag_name(lyrics: Lyrics) -> str:
    return {
        LyricsType.PLAIN: TAG_PLAIN,
        LyricsType.SYNCED: TAG_SYNCED,
        LyricsType.WORD: TAG_WORD,
    }[lyrics.type]


# ---------------------------------------------------------------------- #
# Container writers
# ---------------------------------------------------------------------- #
def _embed_mp3(path: Path, lyrics: Lyrics) -> None:
    from mutagen.id3 import ID3, ID3NoHeaderError, TXXX, USLT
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
    # Remove previous musicdwn lyric frames, then write the fresh one.
    # ID3 dicts are keyed by frame HashKey (``USLT:desc:lang``, ``APIC:``),
    # so plain "USLT" lookups never match — scan the keys instead.
    # ``TAG_SOURCE`` ("LYRICS_SOURCE") is a distinct TXXX desc and never
    # collides with the lyric descs; it gets the same hygiene treatment.
    for key in list(tags.keys()):
        if key.startswith("USLT:") and isinstance(tags[key], USLT):
            if tags[key].desc in (TAG_PLAIN, TAG_SYNCED, _LEGACY_TAG_SYNCED):
                del tags[key]
        elif isinstance(tags[key], TXXX) and tags[key].desc in (
                TAG_WORD, TAG_SOURCE, _LEGACY_TAG_WORD):
            del tags[key]
    text = _render(lyrics)
    if lyrics.type == LyricsType.WORD:
        tags.add(TXXX(encoding=3, desc=TAG_WORD, text=text))
    else:
        desc = TAG_PLAIN if lyrics.type == LyricsType.PLAIN else TAG_SYNCED
        tags.add(USLT(encoding=3, lang="eng", desc=desc, text=text))
    source = render_attribution(lyrics.attribution)
    if source:
        # Text frame (TXXX), not WXXX — the attribution is prose, not a URL.
        tags.add(TXXX(encoding=3, desc=TAG_SOURCE, text=source))
    audio.save()


def _embed_ogg(path: Path, lyrics: Lyrics) -> None:
    from mutagen.oggopus import OggOpus

    try:
        audio = OggOpus(path)
    except Exception as exc:
        raise EmbedError(f"cannot read opus file {path}: {exc}") from exc
    tags = audio.tags
    if tags is None:
        raise EmbedError(f"opus file has no Vorbis comment block: {path}")
    for name in (TAG_PLAIN, TAG_WORD, TAG_SOURCE, _LEGACY_TAG_WORD,
                 TAG_SYNCED, _LEGACY_TAG_SYNCED):
        if name in tags:
            del tags[name]
    tags[_tag_name(lyrics)] = [_render(lyrics)]
    source = render_attribution(lyrics.attribution)
    if source:
        tags[TAG_SOURCE] = [source]
    audio.save()


def _embed_mp4(path: Path, lyrics: Lyrics) -> None:
    from mutagen.mp4 import MP4, MP4FreeForm, MP4Tags

    try:
        audio = MP4(path)
    except Exception as exc:
        raise EmbedError(f"cannot read m4a {path}: {exc}") from exc
    if audio.tags is None:
        audio.tags = MP4Tags()
    tags = audio.tags
    name = _tag_name(lyrics)
    # Drop previous musicdwn freeform atoms — current and legacy names, plus
    # the attribution atom (it is deleted even when the new lyrics carry no
    # attribution, so a stale LYRICS_SOURCE never survives a re-embed).
    for key in list(tags.keys()):
        if not isinstance(key, str):
            continue
        prefix = "----:com.apple.iTunes:"
        if key.startswith(prefix + name) or \
                key.startswith(prefix + TAG_SOURCE) or \
                key.startswith(prefix + _LEGACY_TAG_WORD) or \
                key.startswith(prefix + _LEGACY_TAG_SYNCED):
            del tags[key]
    key = f"----:com.apple.iTunes:{name}"
    tags[key] = MP4FreeForm(_render(lyrics).encode("utf-8"))
    source = render_attribution(lyrics.attribution)
    if source:
        tags[f"----:com.apple.iTunes:{TAG_SOURCE}"] = MP4FreeForm(
            source.encode("utf-8"))
    audio.save()


_WRITERS = {
    "mp3": _embed_mp3,
    "ogg": _embed_ogg,
    "mp4": _embed_mp4,
}


def _writer_for(path: Path):
    ext = path.suffix.lower()
    if ext in _MP3_EXTS:
        return _WRITERS["mp3"]
    if ext in _OGG_EXTS:
        return _WRITERS["ogg"]
    if ext in _MP4_EXTS:
        return _WRITERS["mp4"]
    raise EmbedError(f"unsupported audio format for metadata embedding: {ext}")


# ---------------------------------------------------------------------- #
# Sidecar writer
# ---------------------------------------------------------------------- #
def _is_marked_sidecar(path: Path) -> bool:
    try:
        return os.getxattr(path, _SIDECAR_XATTR) == b"1"
    except OSError:
        return False


def _mark_sidecar(path: Path) -> None:
    try:
        os.setxattr(path, _SIDECAR_XATTR, b"1")
    except OSError as exc:  # pragma: no cover - filesystem dependent
        log.debug("cannot mark sidecar %s: %s", path, exc)


def _embed_sidecar(path: Path, lyrics: Lyrics) -> Path:
    if lyrics.type == LyricsType.PLAIN:
        out = path.with_suffix(".txt")
        opposite = path.with_suffix(".lrc")
    else:
        out = path.with_suffix(".lrc")
        opposite = path.with_suffix(".txt")
    content = _render(lyrics)
    if not content.strip():
        raise EmbedError(f"refusing to write empty sidecar lyrics: {out}")
    tmp_name: Optional[str] = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=out.parent, prefix=f".{out.name}.", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, out)
        tmp_name = None
        _mark_sidecar(out)
        if opposite.exists():
            opposite.unlink()
    except OSError as exc:
        raise EmbedError(f"cannot write sidecar lyrics to {out}: {exc}") from exc
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    log.debug("sidecar lyrics written to %s", out)
    return out


def _verify_sidecar(path: Path, expected: str) -> None:
    try:
        actual = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise EmbedError(f"cannot read sidecar lyrics {path}: {exc}") from exc
    if not actual.strip():
        raise EmbedError(f"sidecar lyrics read-back empty for {path}")
    if actual != expected:
        raise EmbedError(f"sidecar lyrics read-back mismatch for {path}")


# ---------------------------------------------------------------------- #
# Public API
# ---------------------------------------------------------------------- #
def embed_lyrics(path: Path, lyrics: Lyrics, mode: str = "metadata") -> Optional[Path]:
    """Embed ``lyrics`` into ``path``; returns the sidecar path in sidecar mode."""
    # Refuse empty/whitespace-only payloads BEFORE any writer runs (both
    # modes): an empty tag/sidecar would fail read-back anyway, and leaving
    # it behind would make has_lyrics() report lyrics that are not there.
    expected = _render(lyrics)
    if not expected.strip():
        raise EmbedError(f"refusing to write empty lyrics for {path}")
    if mode == "sidecar":
        out = _embed_sidecar(path, lyrics)
        _verify_sidecar(out, expected)
        _ffprobe_check(path)
        return out
    writer = _writer_for(path)
    writer(path, lyrics)
    # When the lyrics carry attribution, verify the LYRICS_SOURCE tag reads
    # back exactly (missing/corrupted tag -> EmbedError, same contract as the
    # lyrics read-back).  Sidecar mode never gets here — tags stay untouched.
    expected_source = (render_attribution(lyrics.attribution)
                       if lyrics.attribution is not None else None)
    verify(path, expected_source=expected_source)
    return None


def has_lyrics(path: Path) -> bool:
    """Whether ``path`` (or its sidecar) already carries musicdwn lyrics.

    Never raises — unreadable/broken files simply report ``False``.  An audio
    file whose ``LYRICS`` tag exists but is empty/whitespace-only also reports
    ``False`` (consistent with ``verify()``'s read-back check).
    Sidecars are validated more strictly: an ``.lrc`` must parse as real
    timestamped LRC, and a ``.txt`` must be non-empty and carry the
    musicdwn sidecar marker (so an unrelated text file is not counted).
    """
    try:
        if path.suffix.lower() in _MP3_EXTS | _OGG_EXTS | _MP4_EXTS:
            # An empty/whitespace-only LYRICS tag must not count as lyrics
            # present — verify() rejects the same content on read-back.
            if _read_back(path).strip():
                return True
    except Exception:
        pass
    # Sidecar files count regardless of the current embed mode.
    lrc = path.with_suffix(".lrc")
    if lrc.is_file():
        try:
            from .providers.parsing import parse_lrc
            text = lrc.read_text(encoding="utf-8")
            if text.strip() and parse_lrc(text):
                return True
        except Exception:
            pass
    txt = path.with_suffix(".txt")
    if txt.is_file() and _is_marked_sidecar(txt):
        try:
            if txt.read_text(encoding="utf-8").strip():
                return True
        except Exception:
            pass
    return False


def verify(path: Path, expected_source: Optional[str] = None) -> str:
    """Re-open the file and read the lyrics back; raises :class:`EmbedError`.

    Also runs ``ffprobe`` (when available) to confirm the container is still
    valid after tagging.  When ``expected_source`` is not ``None``, the
    ``LYRICS_SOURCE`` attribution is read back as well and must match exactly
    (a missing or corrupted tag raises :class:`EmbedError`).
    """
    text = _read_back(path)
    if not text.strip():
        raise EmbedError(f"lyrics read-back empty for {path}")
    _ffprobe_check(path)
    if expected_source is not None:
        actual = _read_source_back(path)
        if actual != expected_source:
            raise EmbedError(
                f"LYRICS_SOURCE read-back mismatch for {path}: "
                f"expected {expected_source!r}, got {actual!r}")
    return text


def _read_source_back(path: Path) -> Optional[str]:
    """Read the ``LYRICS_SOURCE`` tag back per container; ``None`` when absent.

    Never raises for a *missing* tag — that is the caller's signal to fail
    the read-back check when an attribution was expected.
    """
    ext = path.suffix.lower()
    if ext in _MP3_EXTS:
        from mutagen.id3 import ID3, TXXX
        from mutagen.mp3 import MP3

        audio = MP3(path)
        tags = audio.tags
        if tags is None:
            return None
        for key in tags.keys():
            frame = tags[key]
            if isinstance(frame, TXXX) and frame.desc == TAG_SOURCE:
                value = frame.text
                if isinstance(value, (list, tuple)):
                    value = value[0] if value else ""
                return str(value)
        return None
    if ext in _OGG_EXTS:
        from mutagen.oggopus import OggOpus

        audio = OggOpus(path)
        if TAG_SOURCE not in audio.tags:
            return None
        value = audio.tags[TAG_SOURCE]
        if isinstance(value, (list, tuple)):
            value = value[0] if value else ""
        return str(value)
    if ext in _MP4_EXTS:
        from mutagen.mp4 import MP4

        audio = MP4(path)
        key = f"----:com.apple.iTunes:{TAG_SOURCE}"
        if audio.tags is None or key not in audio.tags:
            return None
        value = audio.tags[key]
        if isinstance(value, (list, tuple)):
            if not value:
                return ""
            value = value[0]
        return bytes(value).decode("utf-8", "replace")
    return None


def _read_back(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in _MP3_EXTS:
        from mutagen.id3 import ID3, TXXX, USLT
        from mutagen.mp3 import MP3

        audio = MP3(path)
        tags = audio.tags
        if tags is None:
            raise EmbedError(f"no ID3 tags after save: {path}")
        for key in tags.keys():
            frame = tags[key]
            if isinstance(frame, TXXX) and frame.desc in (TAG_WORD,
                                                          _LEGACY_TAG_WORD):
                return str(frame.text)
            if isinstance(frame, USLT) and frame.desc in (
                    TAG_PLAIN, TAG_SYNCED, _LEGACY_TAG_SYNCED):
                return str(frame.text)
        raise EmbedError(f"no lyrics frame found after save: {path}")
    if ext in _OGG_EXTS:
        from mutagen.oggopus import OggOpus

        audio = OggOpus(path)
        # Preference: unified tag, then legacy word, then legacy synced.
        for name in (TAG_WORD, _LEGACY_TAG_WORD, TAG_SYNCED,
                     _LEGACY_TAG_SYNCED, TAG_PLAIN):
            if name in audio.tags:
                value = audio.tags[name]
                if isinstance(value, (list, tuple)):
                    value = value[0]
                return str(value)
        raise EmbedError(f"no lyrics comment after save: {path}")
    if ext in _MP4_EXTS:
        from mutagen.mp4 import MP4

        audio = MP4(path)
        for name in (TAG_WORD, _LEGACY_TAG_WORD, TAG_SYNCED,
                     _LEGACY_TAG_SYNCED, TAG_PLAIN):
            key = f"----:com.apple.iTunes:{name}"
            if key in audio.tags:
                value = audio.tags[key]
                if isinstance(value, (list, tuple)) and value:
                    value = value[0]
                return bytes(value).decode("utf-8", "replace")
        raise EmbedError(f"no freeform lyric atom after save: {path}")
    raise EmbedError(f"unsupported audio format for validation: {ext}")


def _ffprobe_check(path: Path) -> None:
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        log.debug("ffprobe not available; skipping container validation")
        return
    try:
        proc = subprocess.run(
            [ffprobe, "-v", "error", str(path)],
            capture_output=True, text=True, timeout=30,
        )
    except subprocess.TimeoutExpired:
        raise EmbedError(f"ffprobe timed out on {path}") from None
    if proc.returncode != 0:
        raise EmbedError(
            f"ffprobe validation failed for {path}: {proc.stderr.strip()[:300]}")
