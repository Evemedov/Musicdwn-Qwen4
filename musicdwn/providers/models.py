"""Shared data models for lyrics providers.

A :class:`Lyrics` object carries lyrics of exactly one :class:`LyricsType`
(word-synced, line-synced or plain).  Providers never mix types in a single
result.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
from typing import Optional


class LyricsType(IntEnum):
    """Lyrics types ordered by strict search priority (best first)."""

    WORD = 1    # word-synced (karaoke, per-word timestamps)
    SYNCED = 2  # line-synced (LRC)
    PLAIN = 3   # plain text, no timestamps

    @property
    def label(self) -> str:
        return {
            LyricsType.WORD: "word-synced",
            LyricsType.SYNCED: "line-synced",
            LyricsType.PLAIN: "plain",
        }[self]


def format_timestamp(seconds: float, inline: bool = False) -> str:
    """Format seconds as an LRC timestamp.

    ``[mm:ss.xx]`` for line timestamps, ``<mm:ss.xx>`` when ``inline`` is
    true (used for the nested word timestamps of enhanced LRC).
    """
    if seconds is None or seconds < 0:
        seconds = 0.0
    # Round to centiseconds first so values such as 59.999 carry into the
    # next minute instead of producing invalid ``[01:60.00]`` timestamps.
    total_cs = int(round(float(seconds) * 100))
    minutes, cs = divmod(total_cs, 6000)
    body = f"{minutes:02d}:{cs // 100:02d}.{cs % 100:02d}"
    return f"<{body}>" if inline else f"[{body}]"


@dataclass
class LyricsWord:
    """A single word with its own timing (word-synced lyrics)."""

    start: float
    end: Optional[float]
    text: str
    # ``True`` when this word's text continues directly after the previous
    # word with no whitespace in the source (e.g. lrc.red splitting
    # "chemicals" into the adjacent fragments "chem"/"i"/"cals").  Renderers
    # glue such words to the previous one instead of inserting a space, so
    # every fragment keeps its own timestamps without re-introducing spaces.
    no_space_before: bool = False


def join_words(words: list[LyricsWord]) -> str:
    """Join word texts into a line, gluing ``no_space_before`` words."""
    out = ""
    for word in words:
        text = word.text.strip()
        if not text:
            continue
        if out and not word.no_space_before:
            out += " "
        out += text
    return out


@dataclass
class LyricsLine:
    """One lyric line; ``words`` is only set for word-synced lyrics."""

    start: float
    end: Optional[float] = None
    text: str = ""
    words: Optional[list[LyricsWord]] = None


@dataclass
class LyricsAttribution:
    """Credit line for a lyrics sheet (Unison license requires attribution)."""

    source: str                       # e.g. "Unison (Better Lyrics)"
    submitter: Optional[str] = None   # display name
    submitter_url: Optional[str] = None  # /curator/<keyId> page
    page_url: Optional[str] = None    # /song/<videoId> page


def render_attribution(attr: Optional[LyricsAttribution]) -> str:
    """Render the ``LYRICS_SOURCE`` tag value (PROGRESS.md decision D5).

    ``Unison (Better Lyrics) — submitted by <displayName> (<curatorUrl>) — <songUrl>``

    The "submitted by …" segment is omitted when there is no submitter, the
    "— <songUrl>" segment when there is no page URL, and ``attr is None``
    yields ``""`` (nothing to write).
    """
    if attr is None:
        return ""
    segments = [attr.source]
    if attr.submitter:
        segment = f"submitted by {attr.submitter}"
        if attr.submitter_url:
            segment += f" ({attr.submitter_url})"
        segments.append(segment)
    if attr.page_url:
        segments.append(attr.page_url)
    return " — ".join(segments)


@dataclass
class Lyrics:
    """Lyrics of a single type, ready for embedding."""

    type: LyricsType
    provider: str = ""
    lines: list[LyricsLine] = field(default_factory=list)
    attribution: Optional[LyricsAttribution] = None  # trailing defaulted field

    @property
    def text(self) -> str:
        """Plain-text rendering of the lyrics (newlines between lines)."""
        return "\n".join(line.text for line in self.lines if line.text)

    def is_empty(self) -> bool:
        return not self.text.strip()

    def to_lrc(self) -> str:
        """Render as LRC.

        Line-synced lyrics render as standard ``[mm:ss.xx]text`` lines.
        Word-synced lyrics render as *enhanced* LRC: a line timestamp
        followed by nested inline word timestamps ``<mm:ss.xx>word``.
        Empty lines (instrumental-gap markers, PROGRESS.md plan) render as
        a bare ``[mm:ss.xx]`` with no text and no inline stamps — players
        render their own symbol for them.
        """
        if self.type == LyricsType.PLAIN:
            return self.text
        out: list[str] = []
        for line in self.lines:
            if line.words:
                parts: list[str] = []
                for word in line.words:
                    text = word.text.strip()
                    if not text:
                        continue
                    # Space between tokens — except at the line start and
                    # for word fragments that were glued in the source.
                    sep = "" if (not parts or word.no_space_before) else " "
                    parts.append(
                        sep + format_timestamp(word.start, inline=True) + text)
                if not parts:
                    continue
                out.append(format_timestamp(line.start) + "".join(parts))
            elif not line.text.strip():
                # Instrumental gap: bare timestamp only, never ``<...>``.
                out.append(format_timestamp(line.start))
            else:
                out.append(format_timestamp(line.start) + line.text)
        return "\n".join(out)

    def to_plain(self) -> str:
        """Render without any timestamps."""
        if self.type == LyricsType.PLAIN:
            return self.text
        return "\n".join(line.text for line in self.lines)


@dataclass
class TrackMatch:
    """A candidate track found by a provider, before lyrics are fetched."""

    provider: str
    external_id: str
    title: str
    artist: str
    album: Optional[str] = None
    duration: Optional[float] = None  # seconds
    score: float = 0.0
