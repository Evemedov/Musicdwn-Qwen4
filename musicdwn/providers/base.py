"""Provider base class: HTTP with timeouts, retries, backoff and rate limiting.

Every lyrics provider subclasses :class:`Provider` and implements
:method:`search` and :method:`fetch_lyrics`.  Unavailable or broken providers
raise :class:`ProviderUnavailable` (or any exception, which the orchestrator
catches) and are skipped — they never crash the run.
"""

from __future__ import annotations

import logging
import queue
import random
import threading
import time
from typing import Any, Callable, Optional, TypeVar

T = TypeVar("T")

import httpx

from .. import __version__
from .models import Lyrics, TrackMatch

log = logging.getLogger(__name__)

#: Contact-carrying User-Agent required by some providers (e.g. lrc.red).
USER_AGENT = (
    f"Musicdwn/{__version__} "
    "(https://github.com/evemed/Musicdwn; contact: musicdwn@localhost) httpx"
)


class ProviderError(RuntimeError):
    """Raised when a provider request ultimately fails."""


class ProviderUnavailable(ProviderError):
    """Raised when a provider is not configured / not usable at all."""


class Provider:
    """Base class shared by all lyrics providers."""

    name: str = "base"
    #: Minimum seconds between consecutive requests (mandatory rate limiting).
    min_interval: float = 1.0
    #: Per-request timeout in seconds.
    timeout: float = 10.0
    #: Retries after the first attempt.
    max_retries: int = 3
    #: Backoff base in seconds; delay before attempt *n* is ``backoff_base * 2**n``.
    backoff_base: float = 1.0

    def __init__(self, settings: Optional[dict[str, Any]] = None) -> None:
        self.settings: dict[str, Any] = dict(settings or {})
        self._client: Optional[httpx.Client] = None
        self._last_request: float = 0.0
        #: Successful lyrics fetched by this provider instance (run scope).
        self._lyrics_cache: dict[tuple[str, str], Lyrics] = {}

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    def configured(self) -> bool:
        """Whether this provider can work with the current settings."""
        return True

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def client(self) -> httpx.Client:
        """Lazily create the shared HTTP client."""
        if self._client is None:
            headers = {"User-Agent": self.settings.get("user_agent", USER_AGENT)}
            auth = None
            if self.settings.get("username") and self.settings.get("password"):
                auth = (str(self.settings["username"]), str(self.settings["password"]))
            self._client = httpx.Client(
                timeout=httpx.Timeout(self.timeout),
                follow_redirects=True,
                headers=headers,
                auth=auth,
            )
        return self._client

    # ------------------------------------------------------------------ #
    # HTTP helpers (throttle + retry + exponential backoff)
    # ------------------------------------------------------------------ #
    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_request
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last_request = time.monotonic()

    def request(self, method: str, url: str, *, retries: Optional[int] = None,
                **kwargs: Any) -> httpx.Response:
        """Perform an HTTP request with rate limiting and exponential backoff.

        Retries on transport errors and on 429/5xx responses.  Raises
        :class:`ProviderError` once all attempts are exhausted.
        """
        attempts = (self.max_retries if retries is None else retries) + 1
        last_error: Optional[Exception] = None
        response: Optional[httpx.Response] = None
        for attempt in range(attempts):
            self._throttle()
            try:
                response = self.client().request(method, url, **kwargs)
            except httpx.HTTPError as exc:
                last_error = exc
                response = None
            else:
                if response.status_code not in (429, 500, 502, 503, 504):
                    return response
                last_error = ProviderError(
                    f"HTTP {response.status_code} from {url}")
            if attempt + 1 < attempts:
                delay = self.backoff_base * (2 ** attempt)
                delay += random.uniform(0, 0.25 * delay)
                log.debug(
                    "%s: retrying %s in %.1fs (%s)",
                    self.name, url, delay, last_error,
                )
                time.sleep(delay)
        raise ProviderError(f"{self.name}: request to {url} failed: {last_error}")

    def get_json(self, url: str, **kwargs: Any) -> Any:
        response = self.request("GET", url, **kwargs)
        response.raise_for_status()
        return response.json()

    def get_text(self, url: str, **kwargs: Any) -> str:
        response = self.request("GET", url, **kwargs)
        response.raise_for_status()
        return response.text

    def post_json(self, url: str, **kwargs: Any) -> Any:
        response = self.request("POST", url, **kwargs)
        response.raise_for_status()
        return response.json()

    # ------------------------------------------------------------------ #
    # Non-HTTP provider calls (throttle + retry + timeout)
    # ------------------------------------------------------------------ #
    def _call_with_timeout(self, func: Callable[..., T], args: tuple[Any, ...],
                           kwargs: dict[str, Any], timeout: float) -> T:
        if timeout is None or timeout <= 0:
            return func(*args, **kwargs)
        result_queue: "queue.Queue[tuple[bool, Any]]" = queue.Queue(maxsize=1)

        def target() -> None:
            try:
                result_queue.put((True, func(*args, **kwargs)))
            except BaseException as exc:  # noqa: BLE001 - forwarded to caller
                result_queue.put((False, exc))

        thread = threading.Thread(target=target, daemon=True,
                                  name=f"musicdwn-{self.name}-call")
        thread.start()
        try:
            ok, value = result_queue.get(timeout=timeout)
        except queue.Empty:
            raise ProviderError(
                f"{self.name}: call timed out after {timeout:g}s") from None
        if ok:
            return value
        raise value

    def call(self, func: Callable[..., T], *args: Any,
             retries: Optional[int] = None,
             timeout: Optional[float] = None,
             **kwargs: Any) -> T:
        """Run a non-HTTP provider call with throttle, timeouts and backoff.

        Used by SDK-backed providers (e.g. ``ytmusicapi``) so they share the
        same rate limiting, retry/backoff and timeout policy as HTTP
        providers.  Raises :class:`ProviderError` when all attempts fail.
        """
        attempts = (self.max_retries if retries is None else retries) + 1
        call_timeout = self.timeout if timeout is None else timeout
        last_error: Optional[Exception] = None
        for attempt in range(attempts):
            self._throttle()
            try:
                return self._call_with_timeout(
                    func, args, kwargs, call_timeout)
            except Exception as exc:
                last_error = exc
            if attempt + 1 < attempts:
                delay = self.backoff_base * (2 ** attempt)
                delay += random.uniform(0, 0.25 * delay)
                log.debug(
                    "%s: retrying %s in %.1fs (%s)",
                    self.name, getattr(func, "__name__", "call"), delay,
                    last_error,
                )
                time.sleep(delay)
        raise ProviderError(
            f"{self.name}: call failed after {attempts} attempts: {last_error}")

    # ------------------------------------------------------------------ #
    # Provider interface
    # ------------------------------------------------------------------ #
    def search(self, title: str, artist: str,
               album: Optional[str], duration: Optional[float]) -> list[TrackMatch]:
        """Search for candidate tracks matching the cleaned metadata."""
        raise NotImplementedError

    def search_for_source(self, source_id: str, title: str, artist: str,
                          album: Optional[str], duration: Optional[float]
                          ) -> Optional[list[TrackMatch]]:
        """Build candidates from a known source media id (e.g. a YouTube
        video id), bypassing a metadata search when the provider can use it.

        Return ``None`` to fall back to :meth:`search`.
        """
        return None

    def fetch_lyrics(self, match: TrackMatch) -> Optional[Lyrics]:
        """Fetch lyrics for a match; ``None`` when unavailable."""
        raise NotImplementedError

    # ------------------------------------------------------------------ #
    # Matching helpers
    # ------------------------------------------------------------------ #
    @staticmethod
    def duration_ok(match_duration: Optional[float], track_duration: Optional[float],
                    tolerance: float) -> bool:
        """Duration-based disambiguation within a small tolerance.

        A candidate whose duration is unknown cannot be rejected on duration
        alone; relevance thresholds in the search layer guard against
        unrelated matches.
        """
        if match_duration is None or track_duration is None:
            return True
        return abs(match_duration - track_duration) <= tolerance

    @staticmethod
    def score(title_sim: float, artist_sim: float,
              duration_diff: Optional[float], tolerance: float) -> float:
        """Blend title/artist similarity with duration closeness into [0, 1]."""
        if duration_diff is None:
            duration_part = 0.5
        else:
            duration_part = max(0.0, 1.0 - duration_diff / max(tolerance, 1.0))
        return round(0.5 * title_sim + 0.3 * artist_sim + 0.2 * duration_part, 4)
