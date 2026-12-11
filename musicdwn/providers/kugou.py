"""Kugou metadata-based lyrics provider (best effort).

Searches song metadata via the mobilecdn search API, then looks up LRC lyrics
by song hash.  Kugou rotates its anti-bot measures frequently, so every step
is wrapped and the provider degrades gracefully when endpoints change.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from ..normalize import token_similarity
from .base import Provider, ProviderUnavailable
from .models import Lyrics, TrackMatch
from .parsing import lyrics_from_lrc

log = logging.getLogger(__name__)

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
    "Referer": "http://www.kugou.com/",
}


class KugouProvider(Provider):
    name = "kugou"
    min_interval = 1.5
    timeout = 10.0

    def configured(self) -> bool:
        return True

    def search(self, title: str, artist: str,
               album: Optional[str], duration: Optional[float]) -> list[TrackMatch]:
        params = {
            "keyword": f"{title} {artist}".strip(),
            "page_no": "1",
            "pagesize": "5",
        }
        data = self.get_json(
            "http://mobilecdn.kugou.com/api/v3/search/song",
            params=params, headers=_HEADERS)
        info = ((data or {}).get("data") or {}).get("info") or []
        matches: list[TrackMatch] = []
        for item in info:
            if not isinstance(item, dict):
                continue
            song_hash = item.get("hash")
            if not song_hash:
                continue
            item_title = str(item.get("songname") or "")
            item_artist = str(
                item.get("singername") or item.get("singer_name")
                or item.get("author_name") or "")
            raw_duration = item.get("duration")
            item_duration = float(raw_duration) if isinstance(
                raw_duration, (int, float)) else None
            score = self.score(
                token_similarity(title, item_title),
                token_similarity(artist, item_artist),
                None if duration is None or item_duration is None
                else abs(duration - item_duration),
                10.0,
            )
            matches.append(TrackMatch(
                provider=self.name,
                external_id=str(song_hash),
                title=item_title,
                artist=item_artist,
                album=item.get("album_name"),
                duration=item_duration,
                score=score,
            ))
        return matches

    def fetch_lyrics(self, match: TrackMatch) -> Optional[Lyrics]:
        # Step 1: find lyric candidates for the song hash.
        try:
            data = self.get_json(
                "http://lyrics.kugou.com/search",
                params={"ver": "1", "man": "yes", "client": "mobi",
                        "keyword": match.external_id},
                headers=_HEADERS)
        except Exception as exc:
            log.debug("kugou: lyric search failed for %s: %s",
                      match.external_id, exc)
            return None
        candidates = (data or {}).get("candidates") or []
        if not candidates:
            log.debug("kugou: no lyric candidates for %s", match.external_id)
            return None
        candidate = candidates[0]
        # Step 2: download the LRC content.
        try:
            payload = self.get_json(
                "http://lyrics.kugou.com/download",
                params={"ver": "1", "client": "pc", "fmt": "lrc",
                        "id": candidate.get("id"),
                        "accesskey": candidate.get("accesskey")},
                headers=_HEADERS)
        except Exception as exc:
            log.debug("kugou: lyric download failed for %s: %s",
                      match.external_id, exc)
            return None
        content = (payload or {}).get("content")
        if not isinstance(content, str) or not content.strip():
            return None
        return lyrics_from_lrc(content, self.name)
