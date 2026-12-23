"""Lyrics provider registry and the strict type-priority search orchestration.

Search works along two dimensions — lyrics type and provider:

* **Type priority (strict):** word-synced first, then line-synced (LRC),
  then plain.  All providers are tried for the currently-sought type before
  falling back to the next type; the first provider yielding lyrics of that
  type stops the search.  Types are never mixed across providers.
* **Provider order:** configurable via the config file / CLI; the default
  order covers the working providers in the documented list.  Spotify is
  experimental and opt-in only.

Duration-based matching (within a small tolerance) and a minimum
title/artist relevance threshold disambiguate candidates.  Broken/unavailable
providers are logged and skipped — they never crash the run, and failures are
recorded for an aggregated diagnostic when a diagnostics collector is passed.
"""

from __future__ import annotations

import logging
from typing import Optional

from ..normalize import token_similarity
from .base import Provider, ProviderError, ProviderUnavailable
from .models import Lyrics, LyricsType, TrackMatch

from .kugou import KugouProvider
from .lrclib import LrcLibProvider
from .lrcred import LrcRedProvider
from .netease import NeteaseProvider
from .spotify import SpotifyProvider
from .unison import UnisonProvider
from .ytmusic import YtMusicProvider

log = logging.getLogger(__name__)

#: Provider name → implementation class.
REGISTRY: dict[str, type[Provider]] = {
    "ytmusic": YtMusicProvider,
    "lrcred": LrcRedProvider,
    "lrclib": LrcLibProvider,
    "unison": UnisonProvider,
    "kugou": KugouProvider,
    "netease": NeteaseProvider,
    "spotify": SpotifyProvider,
}

#: Default provider order (working providers; spotify is opt-in only).
#: ``unison`` sits after ``lrclib`` (D2): under strict type priority it is
#: the 3rd WORD source and backstops lrclib's plain/synced coverage.
DEFAULT_ORDER: list[str] = [
    "ytmusic", "lrcred", "lrclib", "unison", "kugou", "netease",
]

__all__ = [
    "REGISTRY", "DEFAULT_ORDER", "Provider", "ProviderError",
    "ProviderUnavailable", "Lyrics", "LyricsType", "TrackMatch",
    "ProviderDiagnostics", "build_providers", "find_lyrics",
]

#: Minimum blended title/artist similarity for a candidate to be considered.
MIN_RELEVANCE = 0.35


class ProviderDiagnostics:
    """Collect provider failures across a run for an aggregated report."""

    def __init__(self) -> None:
        self._issues: dict[str, set[str]] = {}

    def record(self, provider: str, reason: str) -> None:
        self._issues.setdefault(provider, set()).add(str(reason))

    def is_empty(self) -> bool:
        return not self._issues

    def summary(self) -> str:
        parts = []
        for provider in sorted(self._issues):
            reasons = "; ".join(sorted(self._issues[provider]))
            parts.append(f"{provider}: {reasons}")
        return "; ".join(parts)


def build_providers(provider_order: list[str],
                    settings_by_name: Optional[dict[str, dict]] = None
                    ) -> list[Provider]:
    """Instantiate providers in the requested order.

    Unknown names raise ``ValueError`` (configuration validation rejects them
    earlier, but direct callers get the same strict behavior); duplicates are
    ignored so a provider is never queried twice.
    """
    settings_by_name = settings_by_name or {}
    providers: list[Provider] = []
    seen: set[str] = set()
    for name in provider_order:
        cls = REGISTRY.get(name)
        if cls is None:
            raise ValueError(f"unknown lyrics provider {name!r}")
        if name in seen:
            continue
        seen.add(name)
        try:
            provider = cls(settings_by_name.get(name))
        except Exception as exc:  # pragma: no cover - defensive
            log.warning("provider %s failed to initialize: %s — skipped", name, exc)
            continue
        providers.append(provider)
    return providers


def _candidate_relevant(title: str, artist: str, match: TrackMatch) -> bool:
    title_sim = token_similarity(title, match.title)
    if title_sim <= 0:
        return False
    if artist and match.artist:
        relevance = 0.65 * title_sim + 0.35 * token_similarity(artist, match.artist)
    else:
        relevance = title_sim
    return relevance >= MIN_RELEVANCE


def _try_matches(provider: Provider, matches: list[TrackMatch], wanted: LyricsType,
                 title: str, artist: str, duration: Optional[float],
                 tolerance: float,
                 cache: Optional[dict[tuple[str, str], Lyrics]],
                 diagnostics: Optional[ProviderDiagnostics]
                 ) -> tuple[Optional[Lyrics], bool]:
    """Try candidates; return ``(wanted_lyrics, any_nonempty_lyrics_found)``."""
    active_cache = cache
    if active_cache is None:
        active_cache = getattr(provider, "_lyrics_cache", None)
        if active_cache is None:
            active_cache = {}
            provider._lyrics_cache = active_cache
    usable: list[TrackMatch] = []
    for match in matches:
        if not provider.duration_ok(match.duration, duration, tolerance):
            continue
        if not _candidate_relevant(title, artist, match):
            log.debug("provider %s candidate %r/%r rejected by relevance",
                      provider.name, match.title, match.artist)
            continue
        usable.append(match)
    usable.sort(key=lambda m: -m.score)
    produced_any = False
    for match in usable:
        cache_key = (provider.name, match.external_id)
        if cache_key in active_cache:
            lyrics = active_cache[cache_key]
        else:
            try:
                lyrics = provider.fetch_lyrics(match)
            except Exception as exc:
                log.warning("provider %s fetch failed for %r: %s — skipped",
                            provider.name, match.title, exc)
                if diagnostics is not None:
                    diagnostics.record(provider.name, f"fetch failed: {exc}")
                lyrics = None
            if lyrics is not None and not lyrics.is_empty():
                # Cache only successful results — transient failures are not
                # remembered across tracks.
                active_cache[cache_key] = lyrics
        if lyrics is not None and not lyrics.is_empty():
            produced_any = True
            if lyrics.type == wanted:
                log.info(
                    "lyrics found: provider=%s type=%s track=%r artist=%r",
                    provider.name, lyrics.type.label, title, artist,
                )
                return lyrics, True
    return None, produced_any


def find_lyrics(title: str, artist: str,
                album: Optional[str], duration: Optional[float],
                providers: list[Provider],
                tolerance: float = 10.0,
                source_id: Optional[str] = None,
                *, cache: Optional[dict[tuple[str, str], Lyrics]] = None,
                diagnostics: Optional[ProviderDiagnostics] = None
                ) -> Optional[Lyrics]:
    """Search all providers with strict type priority.

    For each type in ``WORD → SYNCED → PLAIN`` every provider is tried in
    order; the first provider that yields lyrics of the currently-sought type
    wins and the search stops.  A provider returning a *worse* type than the
    one being sought is ignored at this level (types are never mixed).

    When ``source_id`` is the media id of the downloaded track (e.g. a
    YouTube video id), providers that support it resolve lyrics directly from
    that id and fall back to metadata search when the source lookup fails or
    yields no lyrics.  ``cache`` can be shared across tracks for a run.
    """
    source_matches: dict[int, list[TrackMatch]] = {}
    source_has_lyrics: dict[int, bool] = {}
    metadata_matches: dict[int, Optional[list[TrackMatch]]] = {}

    for wanted in (LyricsType.WORD, LyricsType.SYNCED, LyricsType.PLAIN):
        log.debug("seeking %s lyrics for %r", wanted.label, title)
        for provider in providers:
            key = id(provider)
            if source_id:
                if key not in source_matches:
                    try:
                        found = provider.search_for_source(
                            source_id, title, artist, album, duration)
                        source_matches[key] = list(found or [])
                    except ProviderUnavailable as exc:
                        log.debug("provider %s source lookup unavailable: %s",
                                  provider.name, exc)
                        if diagnostics is not None:
                            diagnostics.record(
                                provider.name, f"source lookup unavailable: {exc}")
                        source_matches[key] = []
                    except Exception as exc:
                        log.warning(
                            "provider %s source search failed: %s — trying "
                            "metadata search", provider.name, exc)
                        if diagnostics is not None:
                            diagnostics.record(
                                provider.name, f"source lookup failed: {exc}")
                        source_matches[key] = []
                if source_matches[key]:
                    lyrics, produced_any = _try_matches(
                        provider, source_matches[key], wanted, title, artist,
                        duration, tolerance, cache, diagnostics)
                    if lyrics is not None:
                        return lyrics
                    if produced_any:
                        source_has_lyrics[key] = True
                if source_has_lyrics.get(key):
                    # The source id yielded lyrics (possibly of another
                    # type); do not search metadata for this provider.
                    continue

            if key not in metadata_matches:
                try:
                    metadata_matches[key] = provider.search(
                        title, artist, album, duration)
                except ProviderUnavailable as exc:
                    log.debug("provider %s unavailable: %s", provider.name, exc)
                    if diagnostics is not None:
                        diagnostics.record(provider.name, f"unavailable: {exc}")
                    metadata_matches[key] = []
                except Exception as exc:
                    log.warning("provider %s search failed: %s — skipped",
                                provider.name, exc)
                    if diagnostics is not None:
                        diagnostics.record(provider.name, f"search failed: {exc}")
                    metadata_matches[key] = []
            matches = metadata_matches.get(key) or []
            if not matches:
                continue
            lyrics, _ = _try_matches(
                provider, matches, wanted, title, artist, duration, tolerance,
                cache, diagnostics)
            if lyrics is not None:
                return lyrics
    log.debug("no lyrics found for %r by any provider", title)
    return None
