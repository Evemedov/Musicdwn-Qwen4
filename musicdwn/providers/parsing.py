"""Parsers for the lyrics formats exchanged by the providers.

Supported: standard LRC (``[mm:ss.xx]text``), enhanced LRC (nested
``<mm:ss.xx>word`` timestamps), W3C TTML as served by lrc.red (word-level
``<span begin=...>`` inside ``<p>`` lines), netease's ``tlayered``
karaoke JSON, and Lyricsfile YAML (v1.0) as served by lrclib.
"""

from __future__ import annotations

import json
import logging
import math
import re
from typing import Optional
from xml.etree import ElementTree

import yaml

from .models import Lyrics, LyricsLine, LyricsType, LyricsWord, join_words

log = logging.getLogger(__name__)

# 0-99 seconds: real-world LRC files sometimes contain overflow seconds
# (e.g. ``[00:60.50]``); the ``minutes * 60 + seconds`` arithmetic below
# normalizes them.  TTML times are validated separately (no overflow).
_PARTIAL_SECONDS = r"\d{1,2}(?:\.\d{1,3})?"
_LRC_LINE_RE = re.compile(rf"^\[(\d{{1,3}}):({_PARTIAL_SECONDS})\](.*)$")
_LRC_MULTI_RE = re.compile(rf"\[(\d{{1,3}}):({_PARTIAL_SECONDS})\]")
_WORD_STAMP_RE = re.compile(rf"<(\d{{1,3}}):({_PARTIAL_SECONDS})>")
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


def has_enhanced_lrc_timestamps(text: str) -> bool:
    """True when an LRC line carries inline ``<mm:ss.xx>`` word stamps."""
    for line in text.splitlines():
        line = line.strip()
        match = _LRC_LINE_RE.match(line)
        if match and _WORD_STAMP_RE.search(match.group(3)):
            return True
    return False


def classify_text(text: str) -> LyricsType:
    """Classify free-form lyrics text as WORD, SYNCED (LRC), or PLAIN."""
    if has_enhanced_lrc_timestamps(text):
        return LyricsType.WORD
    return LyricsType.SYNCED if has_lrc_timestamps(text) else LyricsType.PLAIN


#: Minimum silence between two sung lines (seconds) that becomes an explicit
#: empty timestamped lyric line marking an instrumental gap (PROGRESS.md
#: plan: ``next_line.start - previous_line.end >= 5.0``).
MIN_INSTRUMENTAL_GAP = 5.0


def _is_gap_line(line: LyricsLine) -> bool:
    """True for empty timestamped lines (instrumental-gap markers)."""
    return not line.words and not (line.text or "").strip()


def insert_instrumental_gaps(
        lines: list[LyricsLine],
        min_gap: float = MIN_INSTRUMENTAL_GAP,
) -> list[LyricsLine]:
    """Normalize explicit gap markers and synthesize missing ones.

    Timed lyrics may carry *empty* timestamped lines (``[mm:ss.xx]`` with no
    text) marking instrumental breaks so players can clear the previous line
    and render their own symbol.  This helper:

    - drops empty lines before the first and after the last non-empty line,
    - collapses consecutive duplicate empty lines,
    - keeps an explicit empty timed line that sits between two sung lines
      (the source's own gap marker — never duplicated),
    - inserts an empty ``LyricsLine(start=prev_end, end=next_start)`` between
      two consecutive non-empty lines when the previous line's end is known
      and ``next_start - prev_end >= min_gap``.

    Standard LRC without end times cannot infer gaps; explicit blank timed
    lines from the source (e.g. lrclib) cover that case.
    """
    # Trim leading/trailing empties and collapse consecutive duplicates.
    cleaned: list[LyricsLine] = []
    for line in lines:
        if _is_gap_line(line):
            if not cleaned or _is_gap_line(cleaned[-1]):
                continue
            cleaned.append(line)
        else:
            cleaned.append(line)
    while cleaned and _is_gap_line(cleaned[-1]):
        cleaned.pop()

    result: list[LyricsLine] = []
    prev_content: Optional[LyricsLine] = None
    marker_since_content = True  # no preceding content line yet
    for line in cleaned:
        if _is_gap_line(line):
            # Explicit gap marker: keep it and suppress a synthesized one
            # for the same interval.
            result.append(line)
            marker_since_content = True
            continue
        if (prev_content is not None
                and prev_content.end is not None
                and not marker_since_content
                and line.start - prev_content.end >= min_gap):
            result.append(LyricsLine(
                start=prev_content.end, end=line.start, text=""))
        result.append(line)
        prev_content = line
        marker_since_content = False
    return result


def parse_lrc(text: str) -> list[LyricsLine]:
    """Parse standard LRC into timed lines.

    Metadata tags (``[ar:...]`` etc.) and non-timestamp lines are ignored.
    A single physical line carrying several timestamps is expanded.
    Explicitly timestamped lines with an empty body (``[02:32.34] ``) are
    preserved as empty lines — they mark instrumental gaps; see
    :func:`insert_instrumental_gaps`.
    """
    lines: list[LyricsLine] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or _META_RE.match(stripped):
            continue
        stamps = list(_LRC_MULTI_RE.finditer(stripped))
        if not stamps:
            continue
        # Detect the maximal run of consecutive leading timestamps: stamps
        # at offset 0 whose start equals the previous stamp's end.
        run_end = 0
        while (run_end < len(stamps) and stamps[run_end].start() == (
                stamps[run_end - 1].end() if run_end > 0 else 0)):
            run_end += 1
        if run_end >= 2:
            # Multi-timestamp line: every stamp in the run shares the body
            # that follows the LAST stamp in the run.
            body = stripped[stamps[run_end - 1].end():].strip()
            for stamp in stamps[:run_end]:
                minutes = int(stamp.group(1))
                seconds = float(stamp.group(2))
                start = minutes * 60 + seconds
                lines.append(LyricsLine(start=start, end=None, text=body))
            continue
        for i, stamp in enumerate(stamps):
            minutes = int(stamp.group(1))
            seconds = float(stamp.group(2))
            start = minutes * 60 + seconds
            end_pos = stamp.end()
            next_pos = stamps[i + 1].start() if i + 1 < len(stamps) else len(stripped)
            body = stripped[end_pos:next_pos].strip()
            lines.append(LyricsLine(start=start, end=None, text=body))
    return insert_instrumental_gaps(lines)


def lyrics_from_lrc(text: str, provider: str) -> Optional[Lyrics]:
    """Parse LRC text; returns ``None`` when nothing usable is found.

    Enhanced LRC (inline ``<mm:ss.xx>`` word stamps) is routed through
    :func:`parse_enhanced_lrc` so it is classified as ``WORD``.
    """
    if has_enhanced_lrc_timestamps(text):
        return parse_enhanced_lrc(text, provider)
    lines = parse_lrc(text)
    if not lines:
        return None
    return Lyrics(type=LyricsType.SYNCED, provider=provider, lines=lines)


def parse_enhanced_lrc(text: str, provider: str) -> Optional[Lyrics]:
    """Parse enhanced LRC (line timestamps + inline ``<mm:ss.xx>`` words).

    Empty timed lines are preserved (instrumental-gap markers).  A trailing
    text-less inline stamp (lrc.red's end-of-line marker, e.g.
    ``...Freeze<02:32.49>``) is captured as the line's end time instead of
    being ignored.
    """
    lines: list[LyricsLine] = []
    any_words = False
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or _META_RE.match(stripped):
            continue
        match = _LRC_LINE_RE.match(stripped)
        if not match:
            continue
        line_start = int(match.group(1)) * 60 + float(match.group(2))
        body = match.group(3)
        stamps = list(_WORD_STAMP_RE.finditer(body))
        # lrc.red appends a trailing text-less <mm:ss.xx> stamp marking the
        # end of the line's singing; use it as the line end (falls back to
        # the last word's end, which is None without such a stamp).
        line_end: Optional[float] = None
        if stamps and not body[stamps[-1].end():].strip():
            line_end = (int(stamps[-1].group(1)) * 60
                        + float(stamps[-1].group(2)))
        words: list[LyricsWord] = []
        prev_had_space = True
        first = True
        for i, stamp in enumerate(stamps):
            w_start = int(stamp.group(1)) * 60 + float(stamp.group(2))
            next_pos = stamps[i + 1].start() if i + 1 < len(stamps) else len(body)
            raw_text = body[stamp.end():next_pos]
            word_text = raw_text.strip()
            if word_text:
                # A word ends when the next stamp begins; the final word's
                # end is only known via a trailing stamp (set below).
                w_end = (int(stamps[i + 1].group(1)) * 60
                         + float(stamps[i + 1].group(2))) if i + 1 < len(stamps) else None
                words.append(LyricsWord(
                    start=w_start,
                    end=w_end,
                    text=word_text,
                    no_space_before=bool(not first and not prev_had_space),
                ))
                first = False
            if raw_text:
                prev_had_space = raw_text[-1].isspace()
        if line_end is not None and words:
            words[-1].end = line_end
        if words:
            any_words = True
            lines.append(LyricsLine(
                start=line_start, end=line_end,
                text=join_words(words), words=words))
        else:
            # No word text: a plain timestamped line — or an empty timed
            # line (gap marker), including bodies carrying only stamps.
            plain = _WORD_STAMP_RE.sub("", body).strip() if stamps else body.strip()
            lines.append(LyricsLine(
                start=line_start, end=line_end, text=plain))
    lines = insert_instrumental_gaps(lines)
    if not lines:
        return None
    return Lyrics(
        type=LyricsType.WORD if any_words else LyricsType.SYNCED,
        provider=provider,
        lines=lines,
    )


def lyrics_from_text(text: str, provider: str) -> Optional[Lyrics]:
    """Parse any provider text payload into correctly classified lyrics.

    Timestamped text always goes through the LRC/enhanced-LRC parsers; only
    genuinely untimed text becomes a single ``PLAIN`` line.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    if has_enhanced_lrc_timestamps(text):
        lyrics = parse_enhanced_lrc(text, provider)
        if lyrics is not None and not lyrics.is_empty():
            return lyrics
    if has_lrc_timestamps(text):
        lyrics = lyrics_from_lrc(text, provider)
        if lyrics is None or lyrics.is_empty():
            return None
        return lyrics
    return Lyrics(
        type=LyricsType.PLAIN,
        provider=provider,
        lines=[LyricsLine(start=0.0, text=text.strip())],
    )


def _ms_to_seconds(value: object) -> Optional[float]:
    """Convert a millisecond timestamp to seconds, or ``None`` if invalid."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return float(value) / 1000.0


def parse_lyricsfile(text: str, provider: str = "lrclib") -> Optional[Lyrics]:
    """Parse Lyricsfile YAML (v1.0) into :class:`Lyrics`.

    Spec: https://github.com/tranxuanthang/lyricsfile/blob/main/SPECIFICATION.md
    Timed ``lines`` with per-word timings yield ``LyricsType.WORD``; timed
    lines without words yield ``SYNCED``; otherwise a non-empty ``plain``
    block is parsed via :func:`lyrics_from_text`.  Empty timed entries (no
    usable text/words) are kept as instrumental-gap markers.  ``metadata.offset_ms``
    is intentionally ignored (its semantics are unresolved in the spec).
    """
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        log.debug("Lyricsfile parse error: %s", exc)
        return None
    if not isinstance(doc, dict):
        return None
    if str(doc.get("version")) != "1.0":
        log.debug("Lyricsfile: unsupported version %r", doc.get("version"))
        return None
    metadata = doc.get("metadata") or {}
    if isinstance(metadata, dict) and metadata.get("instrumental"):
        return None

    raw_lines = doc.get("lines") or []
    if not isinstance(raw_lines, list):
        raw_lines = []
    lines: list[LyricsLine] = []
    for entry in raw_lines:
        if not isinstance(entry, dict):
            continue
        line_start = _ms_to_seconds(entry.get("start_ms"))
        if line_start is None:
            continue
        line_end = _ms_to_seconds(entry.get("end_ms"))
        words: list[LyricsWord] = []
        raw_words = entry.get("words") or []
        if isinstance(raw_words, list):
            prev_raw: Optional[str] = None
            for w in raw_words:
                if not isinstance(w, dict):
                    continue
                raw = w.get("text")
                if not isinstance(raw, str) or not raw.strip():
                    continue
                w_start = _ms_to_seconds(w.get("start_ms"))
                if w_start is None:
                    continue
                w_end = _ms_to_seconds(w.get("end_ms"))
                no_space_before = (
                    bool(words)
                    and prev_raw is not None
                    and not prev_raw[-1:].isspace()
                    and not raw[:1].isspace()
                )
                words.append(LyricsWord(
                    start=w_start,
                    end=w_end,
                    text=raw.strip(),
                    no_space_before=no_space_before,
                ))
                prev_raw = raw
        if line_end is None:
            # No line-level end_ms: fall back to the last word's end_ms.
            for w in reversed(words):
                if w.end is not None:
                    line_end = w.end
                    break
        if words:
            lines.append(LyricsLine(
                start=line_start, end=line_end,
                text=join_words(words), words=words,
            ))
        else:
            # Timed entry without usable words: keep plain text — or an
            # empty timed line (instrumental-gap marker) when there is none.
            entry_text = entry.get("text")
            entry_text = (
                entry_text.strip() if isinstance(entry_text, str) else "")
            lines.append(LyricsLine(
                start=line_start, end=line_end, text=entry_text,
            ))

    lines = insert_instrumental_gaps(lines)
    if lines:
        lyrics_type = (
            LyricsType.WORD
            if any(line.words for line in lines)
            else LyricsType.SYNCED
        )
        lyrics = Lyrics(type=lyrics_type, provider=provider, lines=lines)
        return None if lyrics.is_empty() else lyrics

    plain = doc.get("plain")
    if isinstance(plain, str) and plain.strip():
        return lyrics_from_text(plain, provider)
    return None


_PLAIN_TIME_RE = re.compile(r"^(?:\d+(?:\.\d+)?|\.\d+)$")
_CLOCK_PART_RE = re.compile(r"^\d+(?:\.\d+)?$")


def parse_ttml_time(value: Optional[str]) -> Optional[float]:
    """Parse a TTML time expression: plain seconds or ``[hh:]mm:ss[.f]``."""
    if not value:
        return None
    value = value.strip()
    if _PLAIN_TIME_RE.match(value):
        try:
            seconds = float(value)
        except ValueError:
            return None
        return seconds if math.isfinite(seconds) and seconds >= 0 else None
    parts = value.split(":")
    if len(parts) not in (2, 3):
        return None
    if not all(_CLOCK_PART_RE.match(part) for part in parts):
        return None
    # Only the seconds component may carry a fractional part.
    if any("." in part for part in parts[:-1]):
        return None
    try:
        numbers = [float(part) for part in parts]
    except ValueError:
        return None
    if any(not math.isfinite(n) or n < 0 for n in numbers):
        return None
    if len(parts) == 3:
        hours, minutes, seconds = numbers
        if minutes >= 60 or seconds >= 60:
            return None
        return hours * 3600 + minutes * 60 + seconds
    minutes, seconds = numbers
    if seconds >= 60:
        return None
    return minutes * 60 + seconds


def _parse_ttml_p(elem: ElementTree.Element) -> Optional[LyricsLine]:
    start = parse_ttml_time(elem.get("begin"))
    if start is None:
        return None
    end = parse_ttml_time(elem.get("end"))
    spans = list(elem.iter(f"{{{_TTML_NS}}}span"))
    timed_spans = [
        span for span in spans
        if parse_ttml_time(span.get("begin")) is not None
        or parse_ttml_time(span.get("end")) is not None
    ]
    if not timed_spans:
        text = "".join(elem.itertext()).strip()
        if not text:
            # Empty timed <p>: keep it as an instrumental-gap marker.
            return LyricsLine(start=start, end=end, text="")
        return LyricsLine(start=start, end=end, text=text)

    words: list[LyricsWord] = []
    prev: Optional[ElementTree.Element] = None
    last_word_start = start
    for span in spans:
        text = "".join(span.itertext()).strip()
        if not text:
            continue
        w_start = parse_ttml_time(span.get("begin"))
        w_end = parse_ttml_time(span.get("end"))
        has_timing = w_start is not None or w_end is not None
        word_start = w_start if w_start is not None else (
            last_word_start if has_timing else start)
        # lrc.red sometimes splits one word into adjacent <span> fragments
        # with no whitespace between them (e.g. "chem" + "i" + "cals" for
        # "chemicals"); only a whitespace text node between spans marks a
        # real word boundary.  Keep every fragment as its own word — each
        # with its original timestamps — and flag continuations so renderers
        # glue them back together without re-introducing spaces.
        glued = prev is not None and bool(words) and not (prev.tail or "")
        words.append(LyricsWord(
            start=word_start,
            end=w_end,
            text=text,
            no_space_before=glued,
        ))
        last_word_start = word_start
        prev = span
    if words:
        if end is None:
            # No <p end=...>: fall back to the last word's end.
            for w in reversed(words):
                if w.end is not None:
                    end = w.end
                    break
        return LyricsLine(start=start, end=end, text=join_words(words),
                          words=words)
    text = "".join(elem.itertext()).strip()
    if not text:
        # Empty timed <p>: keep it as an instrumental-gap marker.
        return LyricsLine(start=start, end=end, text="")
    return LyricsLine(start=start, end=end, text=text)


def parse_ttml(xml_text: str, provider: str = "ttml") -> Optional[Lyrics]:
    """Parse lrc.red TTML into :class:`Lyrics`.

    Word-level ``<span>`` timing yields ``LyricsType.WORD``; documents with
    only ``<p>`` line timing (or untimed styling spans) yield ``SYNCED``.
    Instrumental gaps between lines (including gaps between ``<div>``
    groups) are marked with empty timestamped lines — see
    :func:`insert_instrumental_gaps`.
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
    lines = insert_instrumental_gaps(lines)
    if not lines:
        return None
    lyrics_type = LyricsType.WORD if word_count else LyricsType.SYNCED
    return Lyrics(type=lyrics_type, provider=provider, lines=lines)


def parse_tlayered(payload: object) -> Optional[Lyrics]:
    """Parse netease ``tlayered`` karaoke data into word-synced lyrics.

    The payload is a JSON array of ``{"txt": "...", "ss": {"start": ms,
    "dur": ms}}`` entries; ``\\n`` inside ``txt`` marks line boundaries.
    Whitespace in ``txt`` is preserved semantically: adjacent entries with no
    intervening whitespace are glued (CJK / split words), while explicit
    spaces keep their word boundary.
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
    first_in_line = True
    pending_space = False
    # End of the current line's last karaoke entry (ss.start + ss.dur);
    # used so instrumental gaps between entries become visible.
    line_entry_end: Optional[float] = None

    def close_line(end: Optional[float]) -> None:
        nonlocal words, line_start, first_in_line, pending_space, line_entry_end
        if words:
            text = join_words(words)
            lines.append(LyricsLine(start=line_start or 0.0, end=end,
                                    text=text, words=words))
        words = []
        line_start = None
        first_in_line = True
        pending_space = False
        line_entry_end = None

    for entry in data:
        if not isinstance(entry, dict):
            continue
        txt = entry.get("txt") or ""
        if not isinstance(txt, str):
            continue
        ss = entry.get("ss") or {}
        try:
            start_ms = float(ss.get("start", 0) or 0)
            dur_ms = float(ss.get("dur", 0) or 0)
        except (TypeError, ValueError):
            continue
        start = start_ms / 1000.0
        end = (start + dur_ms / 1000.0
               if dur_ms and dur_ms > 0 else None)
        chunks = txt.split("\n")
        for i, chunk in enumerate(chunks):
            if i > 0:
                # Line break: end the previous line at this entry's
                # declared end (ss.dur) when known, else at the chunk's
                # start.
                close_line(end if end is not None else start)
            if not chunk:
                continue
            stripped = chunk.strip()
            if not stripped:
                pending_space = True
                continue
            cleaned = re.sub(r"\s+", " ", stripped)
            leading_space = chunk[:1].isspace()
            trailing_space = chunk[-1:].isspace()
            if line_start is None:
                line_start = start
            has_space_before = (not first_in_line
                                and (pending_space or leading_space))
            words.append(LyricsWord(
                start=start,
                end=end,
                text=cleaned,
                no_space_before=bool(not first_in_line
                                     and not has_space_before),
            ))
            first_in_line = False
            pending_space = trailing_space
        if end is not None:
            line_entry_end = end
    close_line(line_entry_end)
    if not lines:
        return None
    return Lyrics(type=LyricsType.WORD, provider="netease",
                  lines=insert_instrumental_gaps(lines))
