"""Subsonic API provider (``getLyrics`` endpoint, Basic Auth or u/p params)."""

from __future__ import annotations

import logging
from typing import Any, Optional

from .base import Provider, ProviderUnavailable
from .models import Lyrics, LyricsLine, LyricsType, TrackMatch

log = logging.getLogger(__name__)


class SubsonicProvider(Provider):
    """Fetches plain lyrics from a Subsonic-compatible server."""

    name = "subsonic"
    min_interval = 1.0

    def __init__(self, settings: Optional[dict[str, Any]] = None) -> None:
        super().__init__(settings)
        self._cache: dict[tuple[str, str], Optional[str]] = {}

    def configured(self) -> bool:
        return bool(self.settings.get("url"))

    def _base_url(self) -> str:
        return str(self.settings["url"]).rstrip("/")

    def _get_lyrics(self, title: str, artist: str) -> Optional[str]:
        key = (title.casefold(), artist.casefold())
        if key in self._cache:
            return self._cache[key]
        params: dict[str, Any] = {
            "artist": artist,
            "title": title,
            "v": "1.16.1",
            "c": "musicdwn",
            "f": "json",
        }
        # Credentials: either u/p query params or HTTP Basic Auth.
        auth = None
        if self.settings.get("username") and self.settings.get("password"):
            params["u"] = str(self.settings["username"])
            params["p"] = str(self.settings["password"])
        else:
            auth = (str(self.settings.get("username") or ""),
                    str(self.settings.get("password") or ""))
            if not self.settings.get("username"):
                auth = None
        url = f"{self._base_url()}/rest/getLyrics.view"
        try:
            data = self.get_json(url, params=params, auth=auth)
        except Exception as exc:
            log.debug("subsonic: getLyrics failed for %r: %s", title, exc)
            self._cache[key] = None
            return None
        lyrics = (data or {}).get("lyrics")
        if isinstance(lyrics, dict):  # {"lyrics": {"value": "..."}}
            lyrics = lyrics.get("value") or lyrics.get("_value") or lyrics.get("text")
        if isinstance(lyrics, list):
            lyrics = " ".join(str(x) for x in lyrics)
        result = lyrics.strip() if isinstance(lyrics, str) and lyrics.strip() else None
        self._cache[key] = result
        return result

    def search(self, title: str, artist: str,
               album: Optional[str], duration: Optional[float]) -> list[TrackMatch]:
        if not self.configured():
            raise ProviderUnavailable("subsonic: no url configured")
        lyrics = self._get_lyrics(title, artist)
        if not lyrics:
            return []
        return [TrackMatch(
            provider=self.name,
            external_id=f"{artist}|{title}",
            title=title,
            artist=artist,
            album=album,
            duration=duration,
            score=1.0,
        )]

    def fetch_lyrics(self, match: TrackMatch) -> Optional[Lyrics]:
        artist, _, title = match.external_id.partition("|")
        lyrics = self._get_lyrics(title or match.title, artist or match.artist)
        if not lyrics:
            return None
        return Lyrics(
            type=LyricsType.PLAIN,
            provider=self.name,
            lines=[LyricsLine(start=0.0, text=lyrics)],
        )
