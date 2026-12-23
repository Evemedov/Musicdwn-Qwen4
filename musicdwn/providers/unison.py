"""Unison / Better Lyrics community lyrics provider.

Queries the crowdsourced lyrics database at ``unison.betterlyrics.org``.  No
authentication and no configuration are needed — the contact User-Agent
required by the service is inherited from the base :class:`Provider`.

One request returns the whole sheet (lyrics, ``format``, attribution); there
is no separate fetch call, so the search stashes the payload per track and
:meth:`fetch_lyrics` consumes it without a second network round-trip.

Coverage is community-driven and partial: an HTTP 404 means "no sheet for
this track" (not an error), and a 503 means the sheet is still being linked
("pending") — both are treated as "no match for this track now" and never
recorded as provider issues.  Real transport/5xx exhaustion propagates as
:class:`ProviderError` so the orchestrator logs it and continues.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Optional

import httpx

from ..normalize import token_similarity
from .base import Provider, ProviderError
from .models import Lyrics, LyricsAttribution, TrackMatch
from .parsing import lyrics_from_text, parse_ttml

log = logging.getLogger(__name__)

BASE_URL = "https://unison.betterlyrics.org"
LYRICS_ENDPOINT = f"{BASE_URL}/lyrics"

#: Value prefix used for the ``LYRICS_SOURCE`` attribution tag.
ATTRIBUTION_SOURCE = "Unison (Better Lyrics)"


class UnisonProvider(Provider):
    """Community lyrics sheets from Unison (Better Lyrics)."""

    name = "unison"
    #: Small community service — stay polite (D8).
    min_interval = 2.0
    #: Sonora's reference implementation uses a 10 s timeout (D8).
    timeout = 10.0

    def __init__(self, settings: Optional[dict[str, Any]] = None) -> None:
        super().__init__(settings)
        #: Stashed sheets: external_id -> (query params, payload data), so
        #: fetch_lyrics never needs a second network call.
        self._sheets: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}

    # ------------------------------------------------------------------ #
    # Request helpers
    # ------------------------------------------------------------------ #
    def _query(self, params: dict[str, Any]) -> Optional[dict[str, Any]]:
        """GET ``/lyrics`` and return the payload ``data`` dict, or None.

        404 / 503 / ``success:false`` / non-dict body / empty lyrics are
        "no match for this track now" (debug log, no exception, nothing
        stashed — D10).  Transport failures and unexpected statuses/JSON
        errors propagate as :class:`ProviderError` so the orchestrator can
        record them as provider issues and continue.
        """
        try:
            body = self.get_json(LYRICS_ENDPOINT, params=params)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                # No sheet for this track — expected for a partial DB.
                log.debug("unison: no sheet for params=%s (404)", params)
                return None
            raise ProviderError(
                f"unison: unexpected HTTP {exc.response.status_code} "
                f"from {LYRICS_ENDPOINT}") from exc
        except ProviderError as exc:
            if "HTTP 503" in str(exc):
                # 503 = "pending" (BiniLink still linking provider ids) —
                # transient per-track state, not a provider failure (D10).
                log.debug("unison: sheet pending for params=%s (%s)",
                          params, exc)
                return None
            raise
        except (httpx.HTTPError, ValueError) as exc:
            # Transport exhaustion already surfaced as ProviderError inside
            # request(); anything else (e.g. broken JSON) is a real failure.
            raise ProviderError(
                f"unison: request to {LYRICS_ENDPOINT} failed: {exc}") from exc

        if not isinstance(body, dict) or body.get("success") is not True:
            log.debug("unison: no sheet for params=%s (%s)", params,
                      (body or {}).get("error") if isinstance(body, dict)
                      else "non-dict response")
            return None
        data = body.get("data")
        if not isinstance(data, dict):
            log.debug("unison: response data is not a dict for params=%s",
                      params)
            return None
        lyrics = data.get("lyrics")
        if not isinstance(lyrics, str) or not lyrics.strip():
            log.debug("unison: sheet has no lyrics content for params=%s",
                      params)
            return None
        return data

    @staticmethod
    def _external_id(data: dict[str, Any]) -> str:
        """Stable per-run cache key for a sheet (decision D9).

        Sheet id → video id → sha256 of ``song|artist`` (deterministic
        across runs when the API exposes neither id).
        """
        sheet_id = data.get("id")
        if sheet_id not in (None, ""):
            return str(sheet_id)
        video_id = data.get("videoId")
        if video_id not in (None, ""):
            return str(video_id)
        key = f"{data.get('song', '')}|{data.get('artist', '')}"
        return hashlib.sha256(key.encode("utf-8")).hexdigest()

    @staticmethod
    def _nonempty_str(value: Any) -> Optional[str]:
        """Return ``str(value)`` when non-empty, else ``None``."""
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    # ------------------------------------------------------------------ #
    # Provider interface
    # ------------------------------------------------------------------ #
    def search(self, title: str, artist: str,
               album: Optional[str], duration: Optional[float]) -> list[TrackMatch]:
        """Look up a sheet by song/artist metadata (one request per track)."""
        params: dict[str, Any] = {"song": title, "artist": artist}
        if duration is not None:
            # Server-side disambiguation when the duration is known.
            params["duration"] = str(int(duration))
        data = self._query(params)
        if data is None:
            return []
        external_id = self._external_id(data)
        self._sheets[external_id] = (params, data)
        sheet_song = str(data.get("song") or "")
        sheet_artist = str(data.get("artist") or "")
        return [TrackMatch(
            provider=self.name,
            external_id=external_id,
            title=sheet_song,
            artist=sheet_artist,
            album=data.get("album") or None,
            # Unison sheets list no duration — the relevance guard does the
            # work instead (duration-based rejection cannot apply).
            duration=None,
            score=self.score(
                token_similarity(title, sheet_song),
                token_similarity(artist, sheet_artist),
                None,
                10.0,
            ),
        )]

    def search_for_source(self, source_id: str, title: str, artist: str,
                          album: Optional[str], duration: Optional[float]
                          ) -> Optional[list[TrackMatch]]:
        """Resolve a sheet directly by the known YouTube video id.

        Returning an empty list lets ``find_lyrics`` fall through to the
        metadata :meth:`search` automatically, with no diagnostics recorded.
        """
        data = self._query({"v": source_id})
        if data is None:
            return []
        external_id = self._external_id(data)
        self._sheets[external_id] = ({"v": source_id}, data)
        return [TrackMatch(
            provider=self.name,
            external_id=external_id,
            title=str(data.get("song") or title),
            artist=str(data.get("artist") or artist),
            album=data.get("album") or album,
            duration=duration,
            score=1.0,
        )]

    def fetch_lyrics(self, match: TrackMatch) -> Optional[Lyrics]:
        """Consume the stashed sheet for ``match`` — no second request."""
        entry = self._sheets.pop(match.external_id, None)
        if entry is None:
            # Defensive: the orchestrator only fetches right after a search
            # in the same run, so a miss here should not happen.
            log.debug("unison: no stashed sheet for %s", match.external_id)
            return None
        _, data = entry
        text = data.get("lyrics")
        if not isinstance(text, str) or not text.strip():
            return None

        fmt = str(data.get("format") or "").lower()
        if fmt == "ttml":
            # Unison TTML uses the W3C TTML default namespace — the same
            # dialect parse_ttml already handles (lrc.red serves it too).
            lyrics = parse_ttml(text, self.name)
        else:
            # "lrc" (timestamped) and anything else (raw plain text) both go
            # through lyrics_from_text, which classifies SYNCED vs PLAIN.
            lyrics = lyrics_from_text(text, self.name)
        if lyrics is None or lyrics.is_empty():
            return None

        lyrics.attribution = self._attribution(data)
        return lyrics

    # ------------------------------------------------------------------ #
    # Attribution (D5 / Unison license credit requirement)
    # ------------------------------------------------------------------ #
    @staticmethod
    def _attribution(data: dict[str, Any]) -> LyricsAttribution:
        submitter = data.get("submitter")
        submitter_name: Optional[str] = None
        submitter_url: Optional[str] = None
        if isinstance(submitter, dict):
            submitter_name = UnisonProvider._nonempty_str(
                submitter.get("displayName"))
            if submitter_name is not None:
                key_id = UnisonProvider._nonempty_str(submitter.get("keyId"))
                if key_id is not None:
                    submitter_url = f"{BASE_URL}/curator/{key_id}"
        video_id = UnisonProvider._nonempty_str(data.get("videoId"))
        return LyricsAttribution(
            source=ATTRIBUTION_SOURCE,
            submitter=submitter_name,
            submitter_url=submitter_url,
            page_url=f"{BASE_URL}/song/{video_id}" if video_id else None,
        )