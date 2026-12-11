"""Jellyfin media server provider (REST API, ``X-Emby-Token`` auth)."""

from __future__ import annotations

import logging
from typing import Any, Optional

from ..normalize import token_similarity
from .base import Provider, ProviderUnavailable
from .models import Lyrics, LyricsLine, LyricsType, TrackMatch
from .parsing import lyrics_from_lrc

log = logging.getLogger(__name__)


def _jellyfin_duration(raw: Any) -> Optional[float]:
    """Normalize Jellyfin durations (ticks, ms or seconds) to seconds."""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    if value > 1_000_000:      # .NET ticks (100 ns units)
        return value / 10_000_000
    if value > 10_000:         # milliseconds
        return value / 1000
    return value               # already seconds


class JellyfinProvider(Provider):
    """Searches audio items and reads their lyrics via the Jellyfin REST API."""

    name = "jellyfin"
    min_interval = 1.0

    def _base_url(self) -> str:
        return str(self.settings["url"]).rstrip("/")

    def _headers(self) -> dict[str, str]:
        token = self.settings.get("token") or self.settings.get("api_key")
        return {"X-Emby-Token": str(token)} if token else {}

    def configured(self) -> bool:
        return bool(self.settings.get("url"))

    def search(self, title: str, artist: str,
               album: Optional[str], duration: Optional[float]) -> list[TrackMatch]:
        if not self.configured():
            raise ProviderUnavailable("jellyfin: no url configured")
        params = {
            "SearchTerm": f"{title} {artist}".strip(),
            "IncludeItemTypes": "Audio",
            "Recursive": "true",
            "Limit": "10",
        }
        data = self.get_json(f"{self._base_url()}/Items",
                             params=params, headers=self._headers())
        matches: list[TrackMatch] = []
        for item in (data or {}).get("Items", []) or []:
            item_title = item.get("Name") or ""
            item_artist = item.get("AlbumArtist") or item.get("Artist") or ""
            item_album = item.get("Album")
            item_duration = _jellyfin_duration(item.get("Duration"))
            score = self.score(
                token_similarity(title, item_title),
                token_similarity(artist, item_artist),
                None if duration is None or item_duration is None
                else abs(duration - item_duration),
                self._tolerance_hint(),
            )
            matches.append(TrackMatch(
                provider=self.name,
                external_id=str(item.get("Id")),
                title=item_title,
                artist=item_artist,
                album=item_album,
                duration=item_duration,
                score=score,
            ))
        return matches

    @staticmethod
    def _tolerance_hint() -> float:
        return 10.0

    def fetch_lyrics(self, match: TrackMatch) -> Optional[Lyrics]:
        url = f"{self._base_url()}/Items/{match.external_id}/Lyrics"
        try:
            response = self.request("GET", url, headers=self._headers(),
                                    params={"format": "text"})
            response.raise_for_status()
        except Exception as exc:
            log.debug("jellyfin: lyrics fetch failed for %s: %s", match.external_id, exc)
            return None
        text: Optional[str] = None
        try:
            payload = response.json()
            if isinstance(payload, dict):
                text = payload.get("Lyrics") or payload.get("lyrics")
        except ValueError:
            text = response.text
        if not text or not text.strip():
            return None
        text = text.strip()
        lyrics = lyrics_from_lrc(text, self.name)
        if lyrics is not None:
            return lyrics
        return Lyrics(
            type=LyricsType.PLAIN,
            provider=self.name,
            lines=[LyricsLine(start=0.0, text=text)],
        )
