"""Spotify provider — experimental web scraping of open.spotify.com.

Spotify does not offer a public lyrics API and the pages are client-rendered,
so this module is intentionally isolated and best-effort: any failure is
caught, logged and the provider is skipped for the current track.  It never
crashes the run.  If a working scraping approach or library is available it
can be plugged in here without touching the rest of the codebase.
"""

from __future__ import annotations

import logging
import re
from typing import Optional
from urllib.parse import quote

from ..normalize import norm_key
from .base import Provider, ProviderUnavailable
from .models import Lyrics, TrackMatch

log = logging.getLogger(__name__)

_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


class SpotifyProvider(Provider):
    name = "spotify"
    min_interval = 2.0

    def configured(self) -> bool:
        # Always "configured": the module degrades gracefully instead.
        return True

    def search(self, title: str, artist: str,
               album: Optional[str], duration: Optional[float]) -> list[TrackMatch]:
        query = quote(f"{title} {artist}".strip())
        url = f"https://open.spotify.com/search/{query}"
        try:
            html = self.get_text(url, headers=_BROWSER_HEADERS)
        except Exception as exc:
            log.debug("spotify: search page unavailable: %s", exc)
            raise ProviderUnavailable(f"spotify: search failed: {exc}") from exc
        # Look for embedded track URIs in the server-rendered payload and
        # only keep ids whose nearby metadata is relevant to this query.
        track_ids = list(dict.fromkeys(
            re.findall(r"spotify:track:([A-Za-z0-9]{22})", html)))
        if not track_ids:
            log.debug("spotify: no embedded track data found for %r "
                      "(page is client-rendered)", title)
            return []
        title_tokens = set(norm_key(title).split())
        artist_tokens = set(norm_key(artist).split())
        relevant: list[str] = []
        for track_id in track_ids:
            for match in re.finditer(
                    rf"spotify:track:{re.escape(track_id)}", html):
                context = html[max(0, match.start() - 500):
                               match.end() + 500]
                context_tokens = set(norm_key(context).split())
                if not title_tokens or not title_tokens.issubset(context_tokens):
                    continue
                if artist_tokens and not (artist_tokens & context_tokens):
                    continue
                relevant.append(track_id)
                break
        if not relevant:
            log.debug("spotify: no relevant embedded track id for %r", title)
            return []
        # Without an auth token no lyrics can be retrieved; report a relevant
        # match so fetch_lyrics can attempt (and gracefully fail) the lookup.
        return [TrackMatch(
            provider=self.name,
            external_id=relevant[0],
            title=title,
            artist=artist,
            album=album,
            duration=duration,
            score=0.4,
        )]

    def fetch_lyrics(self, match: TrackMatch) -> Optional[Lyrics]:
        # Spotify requires an OAuth token for any lyrics-bearing endpoint;
        # unauthenticated scraping yields nothing usable.  Degrade cleanly.
        log.debug("spotify: no authenticated lyrics source available "
                  "(track %s)", match.external_id)
        return None
