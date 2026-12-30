"""Additional provider tests: query encoding, parsing paths, fallback, cache."""

import base64
from urllib.parse import quote_plus

import httpx
import pytest

from musicdwn.providers import (
    ProviderDiagnostics,
    build_providers,
    find_lyrics,
)
from musicdwn.providers.base import Provider, ProviderError
from musicdwn.providers.kugou import KugouProvider
from musicdwn.providers.lrclib import LrcLibProvider
from musicdwn.providers.lrcred import LrcRedProvider
from musicdwn.providers.models import Lyrics, LyricsLine, LyricsType, TrackMatch
from musicdwn.providers.spotify import SpotifyProvider
from musicdwn.providers.unison import UnisonProvider
from musicdwn.providers.ytmusic import YtMusicProvider


def _mock_client(provider: Provider, handler) -> None:
    provider.min_interval = 0
    provider.max_retries = 0
    provider.backoff_base = 0
    provider._client = httpx.Client(transport=httpx.MockTransport(handler))


# Small word-synced Lyricsfile (v1.0) sample for lrclib provider tests.
LRCLIB_LYRICSFILE_WORD_SAMPLE = """\
version: '1.0'
metadata:
  title: Song
  artist: Artist
  instrumental: false
lines:
- text: Hello world
  start_ms: 1000
  end_ms: 2000
  words:
  - text: 'Hello '
    start_ms: 1000
    end_ms: 1400
  - text: world
    start_ms: 1400
"""

class TestQueryEncoding:
    def test_lrclib_encodes_query_once(self):
        provider = LrcLibProvider({})
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json=[])

        _mock_client(provider, handler)
        raw = "Don't Start Now Déjà Vu AC/DC 夜に駆ける"
        provider.search(raw, "Beyoncé", None, None)
        assert len(seen) == 1
        req = seen[0]
        assert req.url.params["q"] == f"{raw} Beyoncé"
        assert req.url.query == (
            b"q=" + quote_plus(f"{raw} Beyoncé").encode("ascii"))
        assert b"%25" not in req.url.query

    def test_lrcred_encodes_query_once(self):
        provider = LrcRedProvider({})
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"hits": []})

        _mock_client(provider, handler)
        raw = "Déjà Vu Beyoncé"
        provider.search("Déjà Vu", "Beyoncé", None, None)
        assert len(seen) == 1
        req = seen[0]
        assert req.url.params["q"] == raw
        assert req.url.query == b"q=" + quote_plus(raw).encode("ascii")
        assert b"%25" not in req.url.query


class _StaticProvider(Provider):
    name = "static"

    def __init__(self, text: str, lyrics_type: LyricsType = LyricsType.SYNCED):
        super().__init__({})
        self.min_interval = 0
        self.text = text
        self.search_calls = 0
        self.fetch_calls = 0
        self.fetch_fail = False
        self._lyrics_type = lyrics_type

    def search(self, title, artist, album, duration):
        self.search_calls += 1
        return [TrackMatch(
            provider=self.name, external_id="id1", title=title, artist=artist,
            duration=duration, score=1.0)]

    def fetch_lyrics(self, match):
        self.fetch_calls += 1
        if self.fetch_fail:
            raise ProviderError("transient")
        return self._make()

    def _make(self):
        return Lyrics(
            type=self._lyrics_type, provider=self.name,
            lines=[LyricsLine(start=1.0, text=self.text)])


class TestTextClassification:
    def test_lrclib_timestamped_plain_fallback_parses_lines(self):
        provider = LrcLibProvider({})
        text = "[00:12.00]First\n[00:20.00]Second"

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "syncedLyrics": None,
                "plainLyrics": text,
            })

        _mock_client(provider, handler)
        match = TrackMatch(provider="lrclib", external_id="1",
                           title="T", artist="A")
        lyrics = provider.fetch_lyrics(match)
        assert lyrics is not None
        assert lyrics.type == LyricsType.SYNCED
        assert len(lyrics.lines) == 2
        assert lyrics.to_lrc() == text

    def test_yt_music_timestamped_text_parses_lines(self):
        lrc = "[00:01.00]One\n[00:02.00]Two"
        # Reuse lyrics_from_text through the provider parsing path indirectly.
        from musicdwn.providers.parsing import lyrics_from_text
        lyrics = lyrics_from_text(lrc, "ytmusic")
        assert lyrics is not None
        assert lyrics.type == LyricsType.SYNCED
        assert len(lyrics.lines) == 2

    def test_yt_music_provider_keyword_text_is_plain(self):
        provider = YtMusicProvider({})
        provider.min_interval = 0

        class Fake:
            def get_watch_playlist(self, videoId=None, limit=25):
                return {"lyrics": "MPLYt_x"}

            def get_lyrics(self, browseId, timestamps=False):
                return {"lyrics": "plain line one\nplain line two"}

        provider._yt = Fake()
        match = provider.search_for_source("vid", "T", "A", None, None)[0]
        lyrics = provider.fetch_lyrics(match)
        assert lyrics is not None
        assert lyrics.type == LyricsType.PLAIN
        assert len(lyrics.lines) == 1


class TestKugou:
    def test_decode_accepts_wrapped_base64(self):
        raw = base64.encodebytes("[00:01.00]你好".encode("utf-8")).decode()
        assert "\n" in raw
        decoded = KugouProvider._decode_content(raw)
        assert decoded is not None
        assert "[00:01.00]你好" in decoded

    def test_fetch_uses_keyword_hash_and_base64_content(self):
        provider = KugouProvider({})
        requests = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if request.url.path.endswith("/search"):
                return httpx.Response(200, json={
                    "candidates": [{"id": "42", "accesskey": "key"}]})
            content = base64.b64encode(
                "[00:01.00]Hi\n[00:02.00]There".encode("utf-8")).decode()
            return httpx.Response(200, json={"content": content})

        _mock_client(provider, handler)
        match = TrackMatch(
            provider="kugou", external_id="HASH123", title="Song",
            artist="Artist", duration=90.0)
        lyrics = provider.fetch_lyrics(match)
        assert lyrics is not None
        assert lyrics.type == LyricsType.SYNCED
        assert [line.text for line in lyrics.lines] == ["Hi", "There"]
        assert len(requests) == 2
        search_req, download_req = requests
        assert search_req.url.scheme == "https"
        assert search_req.url.params["keyword"] == "Song Artist"
        assert search_req.url.params["hash"] == "HASH123"
        assert download_req.url.scheme == "https"

    def test_search_uses_https(self):
        provider = KugouProvider({})
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"data": {"info": []}})

        _mock_client(provider, handler)
        provider.search("Song", "Artist", None, None)
        assert seen[0].url.scheme == "https"

    def test_search_uses_valid_https_hostname(self):
        provider = KugouProvider({})
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"data": {"info": []}})

        _mock_client(provider, handler)
        provider.search("Song", "Artist", None, None)
        assert seen[0].url.scheme == "https"
        assert seen[0].url.host == "mobiles.kugou.com"


class TestSpotify:
    def test_relevance_filters_embedded_track_id(self):
        provider = SpotifyProvider({})
        relevant_id = "A" * 22
        unrelated_id = "B" * 22
        html = (
            f'<div>Other Noise {unrelated_id} unrelated artist '
            f'spotify:track:{unrelated_id}</div>'
            f'<div>{"padding " * 100}</div>'
            f'<div>Target Song by Target Artist spotify:track:{relevant_id}</div>'
        )
        provider.get_text = lambda url, **kwargs: html
        matches = provider.search("Target Song", "Target Artist", None, None)
        assert len(matches) == 1
        assert matches[0].external_id == relevant_id

    def test_no_relevant_track_returns_empty(self):
        provider = SpotifyProvider({})
        unrelated_id = "B" * 22
        provider.get_text = lambda url, **kwargs: (
            f'<div>Completely Else spotify:track:{unrelated_id}</div>')
        assert provider.search("Target Song", "Target Artist", None, None) == []


class TestYtMusicFallback:
    def test_source_without_lyrics_falls_back_to_metadata_search(self):
        class Fake:
            def __init__(self):
                self.search_calls = 0
                self.watch_ids = []

            def search(self, query, limit=5):
                self.search_calls += 1
                return [{
                    "videoId": "vid2",
                    "title": "Song",
                    "artists": [{"name": "Artist"}],
                    "duration_seconds": 100,
                }]

            def get_watch_playlist(self, videoId=None, limit=25):
                self.watch_ids.append(videoId)
                if videoId == "source":
                    return {"lyrics": None}
                return {"lyrics": "MPLYt_new"}

            def get_lyrics(self, browseId, timestamps=False):
                return {"lyrics": "[00:01.00]Line"}

        provider = YtMusicProvider({})
        provider.min_interval = 0
        fake = Fake()
        provider._yt = fake
        result = find_lyrics(
            "Song", "Artist", None, 100.0, [provider], source_id="source")
        assert result is not None
        assert result.type == LyricsType.SYNCED
        assert fake.search_calls == 1
        assert "source" in fake.watch_ids and "vid2" in fake.watch_ids


class _SourceFailProvider(Provider):
    name = "sourcefail"

    def __init__(self):
        super().__init__({})
        self.min_interval = 0
        self.search_calls = 0

    def search_for_source(self, *args, **kwargs):
        raise RuntimeError("source broken")

    def search(self, title, artist, album, duration):
        self.search_calls += 1
        return [TrackMatch(
            provider=self.name, external_id="id", title=title, artist=artist,
            duration=duration, score=1.0)]

    def fetch_lyrics(self, match):
        return Lyrics(
            type=LyricsType.SYNCED, provider=self.name,
            lines=[LyricsLine(start=1.0, text="found")])


class TestLifecycleAndMatching:
    def test_source_lookup_failure_falls_back_to_metadata(self):
        provider = _SourceFailProvider()
        result = find_lyrics(
            "Song", "Artist", None, None, [provider], source_id="src")
        assert result is not None
        assert provider.search_calls == 1

    def test_unrelated_candidate_is_rejected(self):
        provider = _StaticProvider("unrelated", LyricsType.SYNCED)

        def search(title, artist, album, duration):
            provider.search_calls += 1
            return [TrackMatch(
                provider=provider.name, external_id="id",
                title="Completely Different", artist="Nobody",
                duration=duration, score=1.0)]

        provider.search = search
        assert find_lyrics("Real Song", "Real Artist", None, None,
                           [provider]) is None

    def test_shared_cache_avoids_refetching(self):
        provider = _StaticProvider("cached", LyricsType.SYNCED)
        cache = {}
        first = find_lyrics("Song", "Artist", None, None, [provider],
                            cache=cache)
        second = find_lyrics("Song", "Artist", None, None, [provider],
                             cache=cache)
        assert first is not None and second is not None
        assert provider.fetch_calls == 1
        assert provider.search_calls == 2

    def test_provider_instance_cache_reused_by_default(self):
        provider = _StaticProvider("cached", LyricsType.SYNCED)
        first = find_lyrics("Song", "Artist", None, None, [provider])
        second = find_lyrics("Song", "Artist", None, None, [provider])
        assert first is not None and second is not None
        assert provider.fetch_calls == 1
        assert provider.search_calls == 2

    def test_transient_fetch_failure_not_cached(self):
        provider = _StaticProvider("recovered", LyricsType.SYNCED)
        cache = {}
        provider.fetch_fail = True
        assert find_lyrics("Song", "Artist", None, None, [provider],
                           cache=cache) is None
        assert cache == {}
        provider.fetch_fail = False
        result = find_lyrics("Song", "Artist", None, None, [provider],
                             cache=cache)
        assert result is not None
        assert result.provider == provider.name

    def test_lrcred_does_not_cache_track_fetch_failure(self):
        provider = LrcRedProvider({})
        calls = []

        def get_json(url, **kwargs):
            calls.append(url)
            if len(calls) == 1:
                raise ProviderError("transient")
            return {"files": {}, "sync": "line"}

        provider.get_json = get_json
        assert provider._track("ISRC1") is None
        assert "ISRC1" not in provider._track_cache
        assert provider._track("ISRC1") == {"files": {}, "sync": "line"}
        assert len(calls) == 2

    def test_diagnostics_aggregate_provider_failures(self):
        provider = _StaticProvider("x")
        provider.fetch_fail = False

        def search(title, artist, album, duration):
            raise ProviderError("boom")

        provider.search = search
        diagnostics = ProviderDiagnostics()
        assert find_lyrics("Song", "Artist", None, None, [provider],
                           diagnostics=diagnostics) is None
        assert not diagnostics.is_empty()
        summary = diagnostics.summary()
        assert "static" in summary and "boom" in summary

    def test_build_providers_rejects_unknown_and_dedupes(self):
        assert build_providers(["lrclib", "lrclib"]) and len(
            build_providers(["lrclib", "lrclib"])) == 1
        with pytest.raises(ValueError):
            build_providers(["does-not-exist"])


class TestUnisonRegistry:
    """Registry/order coverage for the unison provider (PROGRESS.md T9)."""

    def test_default_order_places_unison_after_lrclib(self):
        from musicdwn.providers import DEFAULT_ORDER
        assert DEFAULT_ORDER == ["ytmusic", "lrcred", "lrclib", "unison",
                                 "kugou", "netease"]
        assert DEFAULT_ORDER[DEFAULT_ORDER.index("lrclib") + 1] == "unison"

    def test_registry_maps_unison_to_provider_class(self):
        from musicdwn.providers import REGISTRY
        assert REGISTRY["unison"] is UnisonProvider

    def test_build_providers_instantiates_unison(self):
        providers = build_providers(["unison"])
        try:
            assert len(providers) == 1
            assert isinstance(providers[0], UnisonProvider)
            assert providers[0].name == "unison"
            assert providers[0].configured() is True
        finally:
            for provider in providers:
                provider.close()


class TestLrcLibLyricsfile:
    def test_word_synced_lyricsfile_preferred_over_lrc_and_plain(self):
        provider = LrcLibProvider({})

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "hasWordSync": True,
                "lyricsfile": LRCLIB_LYRICSFILE_WORD_SAMPLE,
                "syncedLyrics": "[00:01.00]Hello world",
                "plainLyrics": "Hello world",
            })

        _mock_client(provider, handler)
        match = TrackMatch(provider="lrclib", external_id="1",
                           title="Song", artist="Artist")
        lyrics = provider.fetch_lyrics(match)
        assert lyrics is not None
        assert lyrics.type == LyricsType.WORD
        assert lyrics.provider == "lrclib"
        assert lyrics.lines[0].start == 1.0
        assert lyrics.lines[0].end == 2.0
        assert lyrics.lines[0].text == "Hello world"
        assert lyrics.lines[0].words is not None
        assert [w.text for w in lyrics.lines[0].words] == ["Hello", "world"]
        assert [(w.start, w.end) for w in lyrics.lines[0].words] == [
            (1.0, 1.4), (1.4, None),
        ]

    def test_malformed_lyricsfile_falls_back_to_synced(self):
        provider = LrcLibProvider({})

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "hasWordSync": True,
                "lyricsfile": "version: [unclosed",
                "syncedLyrics": "[00:01.00]First\n[00:02.00]Second",
                "plainLyrics": "First\nSecond",
            })

        _mock_client(provider, handler)
        match = TrackMatch(provider="lrclib", external_id="1",
                           title="Song", artist="Artist")
        lyrics = provider.fetch_lyrics(match)
        assert lyrics is not None
        assert lyrics.type == LyricsType.SYNCED
        assert [line.text for line in lyrics.lines] == ["First", "Second"]

    def test_word_synced_lrclib_wins_over_earlier_line_synced_provider(self):
        # lrcred (line-synced only) listed before lrclib: strict type
        # priority still returns lrclib's WORD result.
        lrcred = _StaticProvider("line-synced", LyricsType.SYNCED)
        lrcred.name = "lrcred"
        lrclib = LrcLibProvider({})

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/v2/search":
                return httpx.Response(200, json=[{
                    "id": 1,
                    "trackName": "Song",
                    "artistName": "Artist",
                    "albumName": "Album",
                    "duration": 100,
                }])
            assert request.url.path == "/api/get/1"
            return httpx.Response(200, json={
                "hasWordSync": True,
                "lyricsfile": LRCLIB_LYRICSFILE_WORD_SAMPLE,
                "syncedLyrics": "[00:01.00]Hello world",
                "plainLyrics": "Hello world",
            })

        _mock_client(lrclib, handler)
        result = find_lyrics("Song", "Artist", None, 100.0, [lrcred, lrclib])
        assert result is not None
        assert result.type == LyricsType.WORD
        assert result.provider == "lrclib"
        assert lrcred.fetch_calls == 1
        assert result.lines[0].words is not None
        assert [w.text for w in result.lines[0].words] == ["Hello", "world"]
