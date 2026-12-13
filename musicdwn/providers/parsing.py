"""Parsers for the lyrics formats exchanged by the providers.

Supported: standard LRC (``[mm:ss.xx]text``), enhanced LRC (nested
``<mm:ss.xx>word`` timestamps — produced, not parsed), W3C TTML as served by
lrc.red (word-level ``<span begin=...>`` inside ``<p>`` lines) and netease's
``tlayered`` karaoke JSON.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Optional
from xml.etree import ElementTree

from .models import Lyrics, LyricsLine, LyricsType, LyricsWord

log = logging.getLogger(__name__)

_LRC_LINE_RE = re.compile(r"^\[(\d{1,3}):(\d{2}(?:\.\d{1,3})?)\](.*)$")
_LRC_MULTI_RE = re.compile(r"\[(\d{1,3}):(\d{2}(?:\.\d{1,3})?)\]")
_META_RE = re.compile(r"^\[[a-zA-Z#]{2,}:.*\]$")

_TTML_NS = "http://www.w3.org/ns/ttml"
_TTML_LRC_NS = "http://lrc.red/lyric-ttml-internal"


def has_lrc_timestamps(text: str) -> bool:
    """True when the text contains LRC-style ``[mm:ss.xx]`` line timestamps."""
    for line in text.splitlines():
        line = line.strip()
        if line and _LRC_LINE_RE.match(line):
            return True
    return False


def classify_text(text: str) -> LyricsType:
    """Classify free-form lyrics text as SYNCED (LRC) or PLAIN."""
    return LyricsType.SYNCED if has_lrc_timestamps(text) else LyricsType.PLAIN


def parse_lrc(text: str) -> list[LyricsLine]:
    """Parse standard LRC into timed lines.

    Metadata tags (``[ar:...]`` etc.) and non-timestamp lines are ignored.
    A single physical line carrying several timestamps is expanded.
    """
    lines: list[LyricsLine] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or _META_RE.match(stripped):
            continue
        stamps = list(_LRC_MULTI_RE.finditer(stripped))
        if not stamps:
            continue
        for i, stamp in enumerate(stamps):
            minutes = int(stamp.group(1))
            seconds = float(stamp.group(2))
            start = minutes * 60 + seconds
            end_pos = stamp.end()
            next_pos = stamps[i + 1].start() if i + 1 < len(stamps) else len(stripped)
            body = stripped[end_pos:next_pos].strip()
            if body:
                lines.append(LyricsLine(start=start, end=None, text=body))
    return lines


def lyrics_from_lrc(text: str, provider: str) -> Optional[Lyrics]:
    """Parse LRC text; returns ``None`` when nothing usable is found."""
    lines = parse_lrc(text)
    if not lines:
        return None
    return Lyrics(type=LyricsType.SYNCED, provider=provider, lines=lines)


def parse_ttml_time(value: Optional[str]) -> Optional[float]:
    """Parse a TTML time expression: plain seconds ("17.193") or clock format."""
    if not value:
        return None
    value = value.strip()
    try:
        return float(value)
    except ValueError:
        pass
    # Clock format: hh:mm:ss[.ms] or mm:ss[.ms]
    parts = value.split(":")
    try:
        numbers = [float(p) for p in parts]
    except ValueError:
        return None
    seconds = 0.0
    for n in numbers:
        seconds = seconds * 60 + n
    return seconds


def _parse_ttml_p(elem: ElementTree.Element) -> Optional[LyricsLine]:
    start = parse_ttml_time(elem.get("begin"))
    if start is None:
        return None
    end = parse_ttml_time(elem.get("end"))
    words: list[LyricsWord] = []
    prev: Optional[ElementTree.Element] = None
    for span in elem.iter(f"{{{_TTML_NS}}}span"):
        text = "".join(span.itertext()).strip()
        if not text:
            continue
        w_start = parse_ttml_time(span.get("begin"))
        w_end = parse_ttml_time(span.get("end"))
        # lrc.red sometimes splits one word into adjacent <span> fragments
        # with no whitespace between them (e.g. "chem" + "i" + "cals" for
        # "chemicals"); only a whitespace text node between spans marks a
        # real word boundary.  Merge fragments back into a single word,
        # keeping the first fragment's start and the last fragment's end.
        if prev is not None and words and not (prev.tail or ""):
            words[-1].text += text
            if w_end is not None:
                words[-1].end = w_end
            prev = span
            continue
        words.append(LyricsWord(
            start=w_start if w_start is not None else start,
            end=w_end,
            text=text,
        ))
        prev = span
    if words:
        line_text = " ".join(w.text for w in words)
        return LyricsLine(start=start, end=end, text=line_text, words=words)
    text = "".join(elem.itertext()).strip()
    if not text:
        return None
    return LyricsLine(start=start, end=end, text=text)


def parse_ttml(xml_text: str, provider: str = "ttml") -> Optional[Lyrics]:
    """Parse lrc.red TTML into :class:`Lyrics`.

    Word-level ``<span>`` timing yields ``LyricsType.WORD``; documents with
    only ``<p>`` line timing yield ``LyricsType.SYNCED``.
    """
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError as exc:
        log.debug("TTML parse error: %s", exc)
        return None
    lines: list[LyricsLine] = []
    word_count = 0

    def walk(elem: ElementTree.Element) -> None:
        nonlocal word_count
        if elem.tag == f"{{{_TTML_NS}}}p":
            line = _parse_ttml_p(elem)
            if line is not None:
                lines.append(line)
                if line.words:
                    word_count += len(line.words)
            return
        for child in elem:
            walk(child)

    walk(root)
    if not lines:
        return None
    lyrics_type = LyricsType.WORD if word_count else LyricsType.SYNCED
    return Lyrics(type=lyrics_type, provider=provider, lines=lines)


def parse_tlayered(payload: object) -> Optional[Lyrics]:
    """Parse netease ``tlayered`` karaoke data into word-synced lyrics.

    The payload is a JSON array of ``{"txt": "...", "ss": {"start": ms,
    "dur": ms}}`` entries; ``\\n`` inside ``txt`` marks line boundaries.
    """
    if isinstance(payload, str):
        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            return None
    else:
        data = payload
    if not isinstance(data, list) or not data:
        return None

    lines: list[LyricsLine] = []
    words: list[LyricsWord] = []
    line_start: Optional[float] = None

    def close_line(end: Optional[float]) -> None:
        nonlocal words, line_start
        if words:
            text = " ".join(w.text for w in words)
            lines.append(LyricsLine(start=line_start or 0.0, end=end,
                                    text=text, words=words))
        words = []
        line_start = None

    for entry in data:
        if not isinstance(entry, dict):
            continue
        txt = entry.get("txt") or ""
        ss = entry.get("ss") or {}
        try:
            start_ms = float(ss.get("start", 0) or 0)
            dur_ms = float(ss.get("dur", 0) or 0)
        except (TypeError, ValueError):
            continue
        start = start_ms / 1000.0
        end = start + (dur_ms / 1000.0 if dur_ms else 0.0) or None
        if line_start is None:
            line_start = start
        chunks = txt.split("\n")
        for i, chunk in enumerate(chunks):
            if i > 0:
                close_line(start)
                line_start = start
            cleaned = chunk.strip()
            if cleaned:
                words.append(LyricsWord(start=start, end=end or None, text=cleaned))
    close_line(None)
    if not lines:
        return None
    return Lyrics(type=LyricsType.WORD, provider="netease", lines=lines)
