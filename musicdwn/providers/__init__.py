"""Lyrics provider registry and the strict type-priority search orchestration.

Search works along two dimensions — lyrics type and provider:

* **Type priority (strict):** word-synced first, then line-synced (LRC),
  then plain.  All providers are tried for the currently-sought type before
  falling back to the next type; the first provider yielding lyrics of that
  type stops the search.  Types are never mixed across providers.
* **Provider order:** configurable via the config file / CLI; the default
  order follows the documented provider list.

Duration-based matching (within a small tolerance) disambiguates candidate
matches (e.g. official vs live version).  Broken/unavailable providers are
logged and skipped — they never crash the run.
"""

from __future__ import annotations

import logging
from typing import Optional

from .base import Provider, ProviderError, ProviderUnavailable
from .models import Lyrics, LyricsType, TrackMatch

from .jellyfin import JellyfinProvider
from .kugou import KugouProvider
from .lrclib import LrcLibProvider
from .lrcred import LrcRedProvider
from .netease import NeteaseProvider
from .plex import PlexProvider
from .spotify import SpotifyProvider
from .subsonic import SubsonicProvider
from .ytmusic import YtMusicProvider

log = logging.getLogger(__name__)

#: Provider name → implementation class.
REGISTRY: dict[str, type[Provider]] = {
    "subsonic": SubsonicProvider,
    "jellyfin": JellyfinProvider,
    "plex": PlexProvider,
    "spotify": SpotifyProvider,
    "ytmusic": YtMusicProvider,
    "lrcred": LrcRedProvider,
    "lrclib": LrcLibProvider,
    "kugou": KugouProvider,
    "netease": NeteaseProvider,
}

#: Default provider order (spec order).
DEFAULT_ORDER: list[str] = list(REGISTRY.keys())

__all__ = [
    "REGISTRY", "DEFAULT_ORDER", "Provider", "ProviderError",
    "ProviderUnavailable", "Lyrics", "LyricsType", "TrackMatch",
    "build_providers", "find_lyrics",
]


def build_providers(provider_order: list[str],
                    settings_by_name: Optional[dict[str, dict]] = None
                    ) -> list[Provider]:
    """Instantiate providers in the requested order.

    Unknown names are logged and skipped; constructors must not fail for
    unconfigured servers (they raise :class:`ProviderUnavailable` at search
    time instead).
    """
    settings_by_name = settings_by_name or {}
    providers: list[Provider] = []
    for name in provider_order:
        cls = REGISTRY.get(name)
        if cls is None:
            log.warning("unknown lyrics provider %r — skipped", name)
            continue
        try:
            provider = cls(settings_by_name.get(name))
        except Exception as exc:  # pragma: no cover - defensive
            log.warning("provider %s failed to initialize: %s — skipped", name, exc)
            continue
        providers.append(provider)
    return providers


def find_lyrics(title: str, artist: str,
                album: Optional[str], duration: Optional[float],
                providers: list[Provider],
                tolerance: float = 10.0,
                source_id: Optional[str] = None) -> Optional[Lyrics]:
    """Search all providers with strict type priority.

    For each type in ``WORD → SYNCED → PLAIN`` every provider is tried in
    order; the first provider that yields lyrics of the currently-sought type
    wins and the search stops.  A provider returning a *worse* type than the
    one being sought is ignored at this level (types are never mixed).

    When ``source_id`` is the media id of the downloaded track (e.g. a
    YouTube video id), providers that support it resolve lyrics directly from
    that id instead of searching by title/artist.
    """
    cache: dict[tuple[str, str], Optional[Lyrics]] = {}
    matches_by_provider: dict[int, Optional[list[TrackMatch]]] = {}

    for wanted in (LyricsType.WORD, LyricsType.SYNCED, LyricsType.PLAIN):
        log.debug("seeking %s lyrics for %r", wanted.label, title)
        for provider in providers:
            key = id(provider)
            if key not in matches_by_provider:
                try:
                    matches = None
                    if source_id:
                        matches = provider.search_for_source(
                            source_id, title, artist, album, duration)
                    if matches is None:
                        matches = provider.search(title, artist, album, duration)
                except ProviderUnavailable as exc:
                    log.debug("provider %s unavailable: %s", provider.name, exc)
                    matches_by_provider[key] = []
                    continue
                except Exception as exc:
                    log.warning("provider %s search failed: %s — skipped",
                                provider.name, exc)
                    matches_by_provider[key] = []
                    continue
                matches_by_provider[key] = matches
            matches = matches_by_provider.get(key) or []
            if not matches:
                continue
            # Duration-based disambiguation within tolerance, then rank.
            usable = [m for m in matches
                      if provider.duration_ok(m.duration, duration, tolerance)]
            usable.sort(key=lambda m: -m.score)
            for match in usable:
                cache_key = (provider.name, match.external_id)
                if cache_key in cache:
                    lyrics = cache[cache_key]
                else:
                    try:
                        lyrics = provider.fetch_lyrics(match)
                    except Exception as exc:
                        log.warning("provider %s fetch failed for %r: %s — skipped",
                                    provider.name, match.title, exc)
                        lyrics = None
                    cache[cache_key] = lyrics
                if (lyrics is not None and not lyrics.is_empty()
                        and lyrics.type == wanted):
                    log.info(
                        "lyrics found: provider=%s type=%s track=%r artist=%r",
                        provider.name, lyrics.type.label, title, artist,
                    )
                    return lyrics
    log.debug("no lyrics found for %r by any provider", title)
    return None
