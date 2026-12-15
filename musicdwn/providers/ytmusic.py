"""YouTube Music lyrics provider (optional ``ytmusicapi`` dependency).

When the downloaded track comes from YouTube Music, its source video id is
already known; the provider resolves lyrics directly from it
(``get_watch_playlist(videoId)`` → lyrics browse id → ``get_lyrics``) instead
of searching by title/artist again.  Searching remains as a fallback when no
source id is available.  When the library is missing or the request fails the
provider is skipped gracefully.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from ..normalize import token_similarity
from .base import Provider, ProviderUnavailable
from .models import Lyrics, LyricsLine, LyricsType, TrackMatch
from .parsing import classify_text, lyrics_from_lrc

log = logging.getLogger(__name__)


class YtMusicProvider(Provider):
    name = "ytmusic"
    min_interval = 1.5

    def __init__(self, settings: Optional[dict[str, Any]] = None) -> None:
        super().__init__(settings)
        self._yt: Any = None

    def _library(self) -> Any:
        if self._yt is None:
            try:
                from ytmusicapi import YTMusic  # type: ignore[import-not-found]
            except ImportError as exc:
                raise ProviderUnavailable(
                    "ytmusic: python-ytmusicapi is not installed "
                    "(pip install ytmusicapi)") from exc
            self._yt = YTMusic()
        return self._yt

    def search(self, title: str, artist: str,
               album: Optional[str], duration: Optional[float]) -> list[TrackMatch]:
        yt = self._library()
        try:
            results = yt.search(f"{title} {artist}".strip(), limit=5)
        except Exception as exc:
            raise ProviderUnavailable(f"ytmusic: search failed: {exc}") from exc
        matches: list[TrackMatch] = []
        for item in results or []:
            item_title = item.get("title") or ""
            item_artists = ", ".join(
                a.get("name", "") for a in (item.get("artists") or [])
                if isinstance(a, dict))
            raw_duration = item.get("duration_seconds") or item.get("duration")
            item_duration: Optional[float] = None
            if isinstance(raw_duration, (int, float)):
                item_duration = float(raw_duration)
            elif isinstance(raw_duration, str) and ":" in raw_duration:
                try:
                    parts = [float(p) for p in raw_duration.split(":")]
                    item_duration = 0.0
                    for p in parts:
                        item_duration = item_duration * 60 + p
                except ValueError:
                    pass
            score = self.score(
                token_similarity(title, item_title),
                token_similarity(artist, item_artists),
                None if duration is None or item_duration is None
                else abs(duration - item_duration),
                10.0,
            )
            matches.append(TrackMatch(
                provider=self.name,
                external_id=str(item.get("videoId")),
                title=item_title,
                artist=item_artists,
                album=(item.get("album") or {}).get("name")
                if isinstance(item.get("album"), dict) else None,
                duration=item_duration,
                score=score,
            ))
        return matches

    def search_for_source(self, source_id: str, title: str, artist: str,
                          album: Optional[str], duration: Optional[float]
                          ) -> Optional[list[TrackMatch]]:
        """Use the known source video id directly — no metadata search."""
        self._library()
        return [TrackMatch(
            provider=self.name,
            external_id=source_id,
            title=title,
            artist=artist,
            album=album,
            duration=duration,
            score=1.0,
        )]

    def fetch_lyrics(self, match: TrackMatch) -> Optional[Lyrics]:
        yt = self._library()
        try:
            browse_id = match.external_id
            # get_lyrics expects the lyrics browse id (MPLYt...), obtained
            # from the watch playlist for a video id.
            if not browse_id.startswith("MPLYt"):
                watch = yt.get_watch_playlist(videoId=browse_id, limit=1)
                browse_id = (watch or {}).get("lyrics") if isinstance(
                    watch, dict) else None
            if not browse_id:
                log.debug("ytmusic: no lyrics browse id for %s",
                          match.external_id)
                return None
            data = yt.get_lyrics(browse_id)
        except Exception as exc:
            log.debug("ytmusic: get_lyrics failed for %s: %s",
                      match.external_id, exc)
            return None
        if not isinstance(data, dict):
            return None
        text = data.get("lyrics")
        if not isinstance(text, str) or not text.strip():
            return None
        text = text.strip()
        lyrics = lyrics_from_lrc(text, self.name)
        if lyrics is not None:
            return lyrics
        return Lyrics(
            type=classify_text(text),
            provider=self.name,
            lines=[LyricsLine(start=0.0, text=text)],
        )
