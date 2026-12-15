"""lrc.red provider — https://lrc.red/api

Serves TTML with word-level synchronization (and LRC / Lyricsfile variants).
The API requires a custom User-Agent naming the app with contact info; the
base :class:`Provider` sends :data:`musicdwn.providers.base.USER_AGENT` by
default and this provider pins its own contact-carrying UA.

Endpoints:
  * ``GET /search.json?q=<query>``            → {"hits": [{isrc, title, artist,
                                                 album, year, duration, ...}]}
  * ``GET /s/<ISRC>.json``                    → track metadata incl. ``sync``
                                                 ("word"/"line") and file URLs
  * ``GET /s/<ISRC>.ttml|.lrc``               → lyrics documents
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from .. import __version__
from ..normalize import token_similarity
from .base import Provider, ProviderUnavailable
from .models import Lyrics, TrackMatch
from .parsing import lyrics_from_text, parse_ttml

log = logging.getLogger(__name__)

#: Custom User-Agent naming the app with contact info (required by lrc.red).
LRRED_USER_AGENT = (
    f"Musicdwn/{__version__} (https://github.com/evemed/Musicdwn; "
    "contact: musicdwn@localhost)"
)


class LrcRedProvider(Provider):
    name = "lrcred"
    min_interval = 1.0
    timeout = 15.0

    def __init__(self, settings: Optional[dict[str, Any]] = None) -> None:
        merged = {"user_agent": LRRED_USER_AGENT}
        merged.update(settings or {})
        super().__init__(merged)
        self._track_cache: dict[str, dict[str, Any]] = {}

    def configured(self) -> bool:
        return True

    @property
    def base_url(self) -> str:
        return str(self.settings.get("url", "https://lrc.red")).rstrip("/")

    def search(self, title: str, artist: str,
               album: Optional[str], duration: Optional[float]) -> list[TrackMatch]:
        query = f"{title} {artist}".strip()
        data = self.get_json(f"{self.base_url}/search.json", params={"q": query})
        hits = (data or {}).get("hits") or []
        matches: list[TrackMatch] = []
        for hit in hits:
            isrc = hit.get("isrc")
            if not isrc:
                continue
            item_duration = hit.get("duration")
            score = self.score(
                token_similarity(title, hit.get("title")),
                token_similarity(artist, hit.get("artist")),
                None if duration is None or not isinstance(item_duration, (int, float))
                else abs(duration - float(item_duration)),
                10.0,
            )
            matches.append(TrackMatch(
                provider=self.name,
                external_id=str(isrc),
                title=str(hit.get("title") or ""),
                artist=str(hit.get("artist") or ""),
                album=hit.get("album"),
                duration=float(item_duration)
                if isinstance(item_duration, (int, float)) else None,
                score=score,
            ))
        return matches

    def _track(self, isrc: str) -> Optional[dict[str, Any]]:
        if isrc in self._track_cache:
            return self._track_cache[isrc]
        try:
            data = self.get_json(f"{self.base_url}/s/{isrc}.json")
        except Exception as exc:
            # Transient failures are not cached; a later attempt can retry.
            log.debug("lrcred: track fetch failed for %s: %s", isrc, exc)
            return None
        if not isinstance(data, dict) or not data:
            return None
        self._track_cache[isrc] = data
        return data

    def fetch_lyrics(self, match: TrackMatch) -> Optional[Lyrics]:
        track = self._track(match.external_id) or {}
        sync = str(track.get("sync") or "").lower()
        files = track.get("files") or {}

        # Word-synced TTML is preferred whenever the track advertises it.
        if sync == "word" or (sync != "line" and files.get("ttml")):
            ttml_url = files.get("ttml") or f"{self.base_url}/s/{match.external_id}.ttml"
            try:
                xml_text = self.get_text(ttml_url)
            except Exception as exc:
                log.debug("lrcred: TTML fetch failed for %s: %s", match.external_id, exc)
                xml_text = ""
            if xml_text:
                lyrics = parse_ttml(xml_text, provider=self.name)
                if lyrics is not None and not lyrics.is_empty():
                    return lyrics

        # Fall back to line-synced LRC, then to the plain Lyricsfile text.
        lrc_url = files.get("lrc") or f"{self.base_url}/s/{match.external_id}.lrc"
        try:
            lrc_text = self.get_text(lrc_url)
        except Exception:
            lrc_text = ""
        if lrc_text:
            lyrics = lyrics_from_text(lrc_text, self.name)
            if lyrics is not None and not lyrics.is_empty():
                return lyrics
        return None
