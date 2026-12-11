"""NetEase (music.163.com) metadata-based lyrics provider.

Search returns song ids; the lyric endpoint then provides:
  * ``tlayered`` — word-synced karaoke data (preferred, parsed to WORD),
  * ``lrc``      — standard line-synced LRC.

NetEase rotates anti-bot measures on its search API (encrypted / blocked
responses); every failure degrades gracefully into a skipped provider.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from ..normalize import token_similarity
from .base import Provider, ProviderUnavailable
from .models import Lyrics, LyricsLine, LyricsType, TrackMatch
from .parsing import lyrics_from_lrc, parse_tlayered

log = logging.getLogger(__name__)

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
    "Referer": "https://music.163.com/",
}


class NeteaseProvider(Provider):
    name = "netease"
    min_interval = 1.5
    timeout = 10.0

    def configured(self) -> bool:
        return True

    def search(self, title: str, artist: str,
               album: Optional[str], duration: Optional[float]) -> list[TrackMatch]:
        try:
            data = self.post_json(
                "https://music.163.com/api/search/get/web",
                data={"s": f"{title} {artist}".strip(), "type": "1",
                      "limit": "5", "offset": "0"},
                headers=_HEADERS)
        except Exception as exc:
            raise ProviderUnavailable(f"netease: search failed: {exc}") from exc
        if not isinstance(data, dict):
            raise ProviderUnavailable("netease: unexpected search response "
                                      "(encrypted or blocked)")
        code = data.get("code")
        result = data.get("result")
        if code != 200 or not isinstance(result, dict):
            # e.g. -462: search requires authentication / is blocked, or the
            # response is the encrypted anti-bot payload.
            raise ProviderUnavailable(
                f"netease: search blocked (code={code}, "
                f"message={data.get('message')!r})")
        songs = result.get("songs") or []
        matches: list[TrackMatch] = []
        for item in songs:
            if not isinstance(item, dict) or "id" not in item:
                continue
            artists = ", ".join(
                a.get("name", "") for a in (item.get("artists") or [])
                if isinstance(a, dict))
            raw_duration = item.get("duration")
            item_duration = float(raw_duration) / 1000.0 if isinstance(
                raw_duration, (int, float)) else None
            score = self.score(
                token_similarity(title, item.get("name")),
                token_similarity(artist, artists),
                None if duration is None or item_duration is None
                else abs(duration - item_duration),
                10.0,
            )
            album_obj = item.get("album")
            matches.append(TrackMatch(
                provider=self.name,
                external_id=str(item["id"]),
                title=str(item.get("name") or ""),
                artist=artists,
                album=album_obj.get("name") if isinstance(album_obj, dict) else None,
                duration=item_duration,
                score=score,
            ))
        return matches

    def fetch_lyrics(self, match: TrackMatch) -> Optional[Lyrics]:
        try:
            data = self.get_json(
                "https://music.163.com/api/song/lyric",
                params={"id": match.external_id, "lv": "1", "kv": "1", "tv": "-1"},
                headers=_HEADERS)
        except Exception as exc:
            log.debug("netease: lyric fetch failed for %s: %s",
                      match.external_id, exc)
            return None
        if not isinstance(data, dict):
            return None
        # Word-synced karaoke data first.
        tlayered = data.get("tlayered")
        if isinstance(tlayered, dict):
            lyrics = parse_tlayered(tlayered.get("lyric"))
            if lyrics is not None and not lyrics.is_empty():
                return lyrics
        lrc_obj = data.get("lrc")
        if isinstance(lrc_obj, dict):
            text = lrc_obj.get("lyric")
            if isinstance(text, str) and text.strip():
                lyrics = lyrics_from_lrc(text, self.name)
                if lyrics is not None and not lyrics.is_empty():
                    return lyrics
                return Lyrics(
                    type=LyricsType.PLAIN,
                    provider=self.name,
                    lines=[LyricsLine(start=0.0, text=text.strip())],
                )
        return None
