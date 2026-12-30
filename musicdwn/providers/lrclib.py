"""lrclib.net provider (v2 API: search tracks first, then fetch lyrics).

Provides plain, LRC (line-synced), and word-synced lyrics via Lyricsfile
(``hasWordSync`` / ``lyricsfile``).  The API asks clients to send an
identifiable User-Agent and limits traffic to ~5 requests/second.

Endpoints:
  * ``GET /api/v2/search?q=<query>``  → lightweight track list
  * ``GET /api/get/<id>``             → full record with ``plainLyrics``,
                                        ``syncedLyrics`` (LRC), and
                                        ``lyricsfile`` (Lyricsfile YAML)
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from .. import __version__
from ..normalize import token_similarity
from .base import Provider, ProviderUnavailable
from .models import Lyrics, LyricsType, TrackMatch
from .parsing import lyrics_from_text, parse_lyricsfile

log = logging.getLogger(__name__)

LRCLIB_USER_AGENT = (
    f"Musicdwn/{__version__} (https://github.com/evemed/Musicdwn; "
    "contact: musicdwn@localhost)"
)


class LrcLibProvider(Provider):
    name = "lrclib"
    base_url = "https://lrclib.net"
    min_interval = 0.5  # API limit is 5 req/s; stay well below
    timeout = 10.0

    def __init__(self, settings: Optional[dict[str, Any]] = None) -> None:
        merged = {"user_agent": LRCLIB_USER_AGENT}
        merged.update(settings or {})
        super().__init__(merged)

    def configured(self) -> bool:
        return True

    def search(self, title: str, artist: str,
               album: Optional[str], duration: Optional[float]) -> list[TrackMatch]:
        query = f"{title} {artist}".strip()
        data = self.get_json(f"{self.base_url}/api/v2/search", params={"q": query})
        if not isinstance(data, list):
            return []
        matches: list[TrackMatch] = []
        for item in data:
            if not isinstance(item, dict) or "id" not in item:
                continue
            raw_duration = item.get("duration")
            item_duration = float(raw_duration) if isinstance(
                raw_duration, (int, float)) else None
            score = self.score(
                token_similarity(title, item.get("trackName")),
                token_similarity(artist, item.get("artistName")),
                None if duration is None or item_duration is None
                else abs(duration - item_duration),
                10.0,
            )
            matches.append(TrackMatch(
                provider=self.name,
                external_id=str(item["id"]),
                title=str(item.get("trackName") or ""),
                artist=str(item.get("artistName") or ""),
                album=item.get("albumName"),
                duration=item_duration,
                score=score,
            ))
        return matches

    def fetch_lyrics(self, match: TrackMatch) -> Optional[Lyrics]:
        try:
            data = self.get_json(f"{self.base_url}/api/get/{match.external_id}")
        except Exception as exc:
            log.debug("lrclib: fetch failed for %s: %s", match.external_id, exc)
            return None
        if not isinstance(data, dict):
            return None
        # Word-synced Lyricsfile wins over the legacy LRC/plain fields.
        # A malformed lyricsfile parses to None and the fallbacks below apply.
        parsed_lyricsfile = None
        lyricsfile = data.get("lyricsfile")
        if isinstance(lyricsfile, str) and lyricsfile.strip():
            parsed_lyricsfile = parse_lyricsfile(lyricsfile, self.name)
            if (parsed_lyricsfile is not None
                    and parsed_lyricsfile.type == LyricsType.WORD
                    and not parsed_lyricsfile.is_empty()):
                return parsed_lyricsfile
        # Prefer line-synced LRC, then plain text.
        synced = data.get("syncedLyrics")
        if isinstance(synced, str) and synced.strip():
            lyrics = lyrics_from_text(synced, self.name)
            if lyrics is not None and not lyrics.is_empty():
                return lyrics
        plain = data.get("plainLyrics")
        if isinstance(plain, str) and plain.strip():
            lyrics = lyrics_from_text(plain, self.name)
            if lyrics is not None and not lyrics.is_empty():
                return lyrics
        # Last resort: a non-word Lyricsfile result (SYNCED/PLAIN).
        return parsed_lyricsfile
