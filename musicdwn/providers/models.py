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
    minutes = int(seconds // 60)
    secs = seconds - minutes * 60
    body = f"{minutes:02d}:{secs:05.2f}"
    return f"<{body}>" if inline else f"[{body}]"


@dataclass
class LyricsWord:
    """A single word with its own timing (word-synced lyrics)."""

    start: float
    end: Optional[float]
    text: str


@dataclass
class LyricsLine:
    """One lyric line; ``words`` is only set for word-synced lyrics."""

    start: float
    end: Optional[float] = None
    text: str = ""
    words: Optional[list[LyricsWord]] = None


@dataclass
class Lyrics:
    """Lyrics of a single type, ready for embedding."""

    type: LyricsType
    provider: str = ""
    lines: list[LyricsLine] = field(default_factory=list)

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
        """
        if self.type == LyricsType.PLAIN:
            return self.text
        out: list[str] = []
        for line in self.lines:
            if line.words:
                parts = [
                    format_timestamp(word.start, inline=True) + word.text.strip()
                    for word in line.words
                    if word.text.strip()
                ]
                if not parts:
                    continue
                out.append(format_timestamp(line.start) + " ".join(parts))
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
