"""Plex media server provider (REST API with ``X-Plex-Token``).

Plex's public REST API has no first-class lyrics endpoint; this provider
searches audio tracks and attempts to read lyrics embedded in track metadata
(``includeLyrics=1``).  When the server does not expose lyrics the provider
degrades gracefully (logs and returns ``None``).
"""

from __future__ import annotations

import logging
from typing import Any, Optional
from xml.etree import ElementTree

from ..normalize import token_similarity
from .base import Provider, ProviderUnavailable
from .models import Lyrics, LyricsLine, LyricsType, TrackMatch
from .parsing import classify_text

log = logging.getLogger(__name__)


class PlexProvider(Provider):
    name = "plex"
    min_interval = 1.0

    def _base_url(self) -> str:
        return str(self.settings["url"]).rstrip("/")

    def _token(self) -> str:
        return str(self.settings.get("token") or "")

    def configured(self) -> bool:
        return bool(self.settings.get("url"))

    def search(self, title: str, artist: str,
               album: Optional[str], duration: Optional[float]) -> list[TrackMatch]:
        if not self.configured():
            raise ProviderUnavailable("plex: no url configured")
        params = {
            "type": "1",  # tracks
            "title": title,
            "X-Plex-Token": self._token(),
        }
        if artist:
            params["artist"] = artist
        text = self.get_text(f"{self._base_url()}/library/sections/all/all",
                             params=params)
        try:
            root = ElementTree.fromstring(text)
        except ElementTree.ParseError as exc:
            raise ProviderUnavailable(f"plex: bad XML response: {exc}") from exc

        matches: list[TrackMatch] = []
        for meta in root.iter("Metadata"):
            if meta.get("type") != "1" and meta.get("type") != "track":
                continue
            item_title = meta.get("title") or ""
            item_artist = meta.get("originalTitle") or meta.get("grandparentTitle") or ""
            item_album = meta.get("parentTitle")
            raw_duration = meta.get("duration")
            item_duration: Optional[float] = None
            if raw_duration:
                try:
                    item_duration = float(raw_duration) / 1000.0  # ms -> s
                except ValueError:
                    pass
            score = self.score(
                token_similarity(title, item_title),
                token_similarity(artist, item_artist),
                None if duration is None or item_duration is None
                else abs(duration - item_duration),
                10.0,
            )
            matches.append(TrackMatch(
                provider=self.name,
                external_id=str(meta.get("ratingKey")),
                title=item_title,
                artist=item_artist,
                album=item_album,
                duration=item_duration,
                score=score,
            ))
        return matches

    def fetch_lyrics(self, match: TrackMatch) -> Optional[Lyrics]:
        url = f"{self._base_url()}/library/metadata/{match.external_id}"
        params = {"includeLyrics": "1", "X-Plex-Token": self._token()}
        try:
            text = self.get_text(url, params=params)
        except Exception as exc:
            log.debug("plex: metadata fetch failed for %s: %s",
                      match.external_id, exc)
            return None
        try:
            root = ElementTree.fromstring(text)
        except ElementTree.ParseError:
            return None
        for meta in root.iter("Metadata"):
            lyrics = meta.get("lyrics") or meta.get("Lyrics")
            if not lyrics:
                for child in meta:
                    if child.tag.lower() == "lyrics" and (child.text or "").strip():
                        lyrics = child.text
                        break
            if lyrics and lyrics.strip():
                lyrics = lyrics.strip()
                lyrics_type = LyricsType.SYNCED if lyrics.startswith("[") \
                    and ":" in lyrics[:10] else LyricsType.PLAIN
                if classify_text(lyrics) == LyricsType.SYNCED:
                    lyrics_type = LyricsType.SYNCED
                return Lyrics(
                    type=lyrics_type,
                    provider=self.name,
                    lines=[LyricsLine(start=0.0, text=lyrics)],
                )
        return None
