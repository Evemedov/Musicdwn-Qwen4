"""Offline tests for the Unison (Better Lyrics) provider and attribution model.

All HTTP is mocked via ``httpx.MockTransport`` (same ``_mock_client`` pattern
as ``test_providers_extra.py``); no live network, no sleeps
(``min_interval=0``, ``max_retries=0``, ``backoff_base=0``).
"""

import hashlib
import re

import httpx
import pytest

from musicdwn.normalize import token_similarity
from musicdwn.providers import (
    ProviderDiagnostics,
    build_providers,
    find_lyrics,
)
from musicdwn.providers.base import USER_AGENT, Provider, ProviderError
from musicdwn.providers.models import (
    Lyrics,
    LyricsAttribution,
    LyricsType,
    TrackMatch,
    render_attribution,
)
from musicdwn.providers.unison import (
    ATTRIBUTION_SOURCE,
    UnisonProvider,
)

BASE_URL = "https://unison.betterlyrics.org"

# Word-level Unison-shaped TTML (W3C default namespace, itunes: attrs).
TTML_WORD = (
    '<tt xmlns="http://www.w3.org/ns/ttml" '
    'xmlns:itunes="http://music.apple.com/lyric-ttml-internal" '
    'itunes:timing="Word">'
    "<body><div>"
    '<p begin="00:00:01.000" end="00:00:06.500">'
    '<span begin="00:00:01.000" end="00:00:01.600">We</span> '
    '<span begin="00:00:01.600" end="00:00:02.100">are</span> '
    '<span begin="00:00:02.100" end="00:00:02.900">explorers</span>'
    "</p>"
    "</div></body></tt>"
)

# Line-only TTML (no word spans) -> SYNCED.
TTML_LINE_ONLY = (
    '<tt xmlns="http://www.w3.org/ns/ttml" '
    'xmlns:itunes="http://music.apple.com/lyric-ttml-internal" '
    'itunes:timing="Line">'
    "<body><div>"
    '<p begin="00:00:02.000" end="00:00:05.000">first line</p>'
    '<p begin="00:00:05.000" end="00:00:09.000">second line</p>'
    "</div></body></tt>"
)

LRC_SYNCED = "[00:01.00]Hello world\n[00:03.50]Second line"

SUBMITTER = {"keyId": "k1", "displayName": "Bob"}
VIDEO_ID = "Ugr4KKK_SqY"


def _sheet(*, fmt: str = "ttml", lyrics: str = TTML_WORD,
           sheet_id=13529, video_id=VIDEO_ID, submitter=SUBMITTER,
           song="Explorer", artist="Justice", album="Hyperdrama") -> dict:
    data: dict = {"song": song, "artist": artist, "lyrics": lyrics,
                  "format": fmt}
    if sheet_id is not None:
        data["id"] = sheet_id
    if album is not None:
        data["album"] = album
    if video_id is not None:
        data["videoId"] = video_id
    if submitter is not None:
        data["submitter"] = submitter
    return data


def _ok(data: dict) -> httpx.Response:
    return httpx.Response(200, json={"success": True, "data": data})


def _mock_client(provider: Provider, handler) -> None:
    provider.min_interval = 0
    provider.max_retries = 0
    provider.backoff_base = 0
    provider._client = httpx.Client(transport=httpx.MockTransport(handler))


def _sheet_handler(data: dict):
    """Handler serving one sheet for every /lyrics query."""
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/lyrics"
        return _ok(data)
    return handler


class TestSearchMapping:
    """Bullet 1: search 200 -> one TrackMatch, D9 external id, score."""

    def test_search_returns_single_match(self):
        provider = UnisonProvider({})
        _mock_client(provider, _sheet_handler(_sheet()))
        matches = provider.search("Explorer", "Justice", None, None)
        assert len(matches) == 1
        m = matches[0]
        assert m.provider == "unison"
        assert m.external_id == "13529"  # str(data["id"]) per D9
        assert m.title == "Explorer"
        assert m.artist == "Justice"
        assert m.album == "Hyperdrama"
        assert m.duration is None  # Unison lists no duration
        provider.close()

    def test_search_score_matches_blend(self):
        provider = UnisonProvider({})
        _mock_client(provider, _sheet_handler(_sheet()))
        m = provider.search("Explorer", "Justice", None, None)[0]
        expected = provider.score(
            token_similarity("Explorer", "Explorer"),
            token_similarity("Justice", "Justice"),
            None, 10.0)
        assert m.score == expected
        provider.close()

    def test_external_id_prefers_sheet_id(self):
        data = _sheet(sheet_id=42, video_id=VIDEO_ID)
        assert UnisonProvider._external_id(data) == "42"

    def test_external_id_falls_back_to_video_id(self):
        data = _sheet(sheet_id=None, video_id=VIDEO_ID)
        assert UnisonProvider._external_id(data) == VIDEO_ID

    def test_external_id_falls_back_to_stable_hash(self):
        data = _sheet(sheet_id=None, video_id=None)  # full sheet, no ids
        first = UnisonProvider._external_id(data)
        second = UnisonProvider._external_id(data)
        other = UnisonProvider._external_id(
            {"song": "Other", "artist": "Justice"})
        assert re.fullmatch(r"[0-9a-f]{64}", first)
        assert first == hashlib.sha256(
            "Explorer|Justice".encode("utf-8")).hexdigest()  # D9 formula
        assert first == second  # deterministic across runs
        assert first != other
        # and through the search pipeline
        provider = UnisonProvider({})
        _mock_client(provider, _sheet_handler(data))
        m = provider.search("Explorer", "Justice", None, None)[0]
        assert m.external_id == first
        provider.close()

    def test_missing_optional_fields(self):
        data = _sheet(album=None)
        provider = UnisonProvider({})
        _mock_client(provider, _sheet_handler(data))
        m = provider.search("Explorer", "Justice", None, None)[0]
        assert m.album is None
        provider.close()


class TestNoMatchPosture:
    """Bullets 2-4: 404 / 503 / success:false / bad payloads -> []."""

    @pytest.mark.parametrize("response", [
        httpx.Response(404, json={"success": False, "error": "Lyrics not found",
                                  "code": "NOT_FOUND"}),
        httpx.Response(503, json={"success": False, "error": "pending"}),
        httpx.Response(200, json={"success": False, "error": "MISSING_QUERY",
                                  "code": "MISSING_QUERY"}),
        httpx.Response(200, json={"success": True, "data": None}),
        httpx.Response(200, json={"success": True, "data": "not-a-dict"}),
        httpx.Response(200, json={"success": True,
                                  "data": {"id": 1, "lyrics": ""}}),
        httpx.Response(200, json={"success": True,
                                  "data": {"id": 1, "lyrics": "   "}}),
    ])
    def test_search_no_match_returns_empty(self, response):
        provider = UnisonProvider({})

        def handler(request: httpx.Request) -> httpx.Response:
            return response

        _mock_client(provider, handler)
        assert provider.search("Unknown Song", "Nobody", None, None) == []
        assert provider._sheets == {}  # nothing stashed/cached
        provider.close()

    @pytest.mark.parametrize("status", [404, 503])
    def test_no_match_via_find_lyrics_has_no_diagnostics(self, status):
        provider = UnisonProvider({})

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(status, json={
                "success": False, "error": "Lyrics not found",
                "code": "NOT_FOUND" if status == 404 else "PENDING"})

        _mock_client(provider, handler)
        diagnostics = ProviderDiagnostics()
        result = find_lyrics("Unknown Song", "Nobody", None, None,
                             [provider], diagnostics=diagnostics)
        assert result is None
        assert diagnostics.is_empty()  # 404/503 are not provider issues
        provider.close()


class TestErrorPosture:
    """Bullet 5 (D10): real failures raise ProviderError; 404/503 never do."""

    def test_transport_error_raises_provider_error(self):
        provider = UnisonProvider({})

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("boom", request=request)

        _mock_client(provider, handler)
        with pytest.raises(ProviderError):
            provider.search("Song", "Artist", None, None)
        provider.close()

    def test_500_exhaustion_raises_provider_error(self):
        provider = UnisonProvider({})

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, json={"error": "boom"})

        _mock_client(provider, handler)
        with pytest.raises(ProviderError):
            provider.search("Song", "Artist", None, None)
        provider.close()

    def test_500_recorded_as_diagnostics_via_find_lyrics(self):
        provider = UnisonProvider({})

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, json={"error": "boom"})

        _mock_client(provider, handler)
        diagnostics = ProviderDiagnostics()
        assert find_lyrics("Song", "Artist", None, None, [provider],
                           diagnostics=diagnostics) is None
        assert not diagnostics.is_empty()
        assert "unison" in diagnostics.summary()
        provider.close()

    @pytest.mark.parametrize("status", [404, 503])
    def test_404_and_503_do_not_raise(self, status):
        provider = UnisonProvider({})

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(status, json={"success": False})

        _mock_client(provider, handler)
        provider.search("Song", "Artist", None, None)  # must not raise
        provider.search_for_source("vid", "Song", "Artist", None, None)
        provider.close()

    def test_broken_json_raises_provider_error(self):
        provider = UnisonProvider({})

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="<html>not json</html>",
                                  headers={"content-type": "text/html"})

        _mock_client(provider, handler)
        with pytest.raises(ProviderError):
            provider.search("Song", "Artist", None, None)
        provider.close()


class TestRequestHygiene:
    """Bullet 6: endpoint, params, contact User-Agent."""

    def test_search_params(self):
        provider = UnisonProvider({})
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(404, json={"success": False})

        _mock_client(provider, handler)
        provider.search("Explorer", "Justice", None, 180.0)
        req = seen[0]
        assert req.method == "GET"
        assert req.url.scheme == "https"
        assert req.url.host == "unison.betterlyrics.org"
        assert req.url.path == "/lyrics"
        assert req.url.params["song"] == "Explorer"
        assert req.url.params["artist"] == "Justice"
        assert req.url.params["duration"] == "180"  # str(int(duration))
        provider.close()

    def test_search_omits_duration_when_unknown(self):
        provider = UnisonProvider({})
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(404, json={"success": False})

        _mock_client(provider, handler)
        provider.search("Explorer", "Justice", None, None)
        assert "duration" not in seen[0].url.params
        provider.close()

    def test_search_for_source_uses_video_id_param(self):
        provider = UnisonProvider({})
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(404, json={"success": False})

        _mock_client(provider, handler)
        provider.search_for_source("Ugr4KKK_SqY", "Explorer", "Justice",
                                   None, None)
        req = seen[0]
        assert req.url.path == "/lyrics"
        assert req.url.params["v"] == "Ugr4KKK_SqY"
        provider.close()

    def test_user_agent_is_contact_ua(self):
        provider = UnisonProvider({})
        try:
            assert provider.client().headers["User-Agent"] == USER_AGENT
        finally:
            provider.close()


class TestSearchForSource:
    """Bullet 7: source path + metadata fallback through find_lyrics."""

    def test_source_hit_returns_single_match(self):
        provider = UnisonProvider({})
        _mock_client(provider, _sheet_handler(_sheet()))
        matches = provider.search_for_source(VIDEO_ID, "Explorer", "Justice",
                                             None, 250.0)
        assert len(matches) == 1
        m = matches[0]
        assert m.provider == "unison"
        assert m.score == 1.0
        assert m.external_id == "13529"  # D9
        assert m.title == "Explorer"
        assert m.artist == "Justice"
        assert m.duration == 250.0
        provider.close()

    @pytest.mark.parametrize("status", [404, 503])
    def test_source_miss_returns_empty(self, status):
        provider = UnisonProvider({})

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(status, json={"success": False})

        _mock_client(provider, handler)
        assert provider.search_for_source("vid", "T", "A", None, None) == []
        provider.close()

    def test_source_miss_falls_back_to_metadata_search(self):
        provider = UnisonProvider({})
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            if "v" in request.url.params:
                # Source path: no sheet for this video id.
                return httpx.Response(
                    404, json={"success": False, "error": "Lyrics not found",
                               "code": "NOT_FOUND"})
            # Metadata path: the sheet exists.
            return _ok(_sheet())

        _mock_client(provider, handler)
        diagnostics = ProviderDiagnostics()
        result = find_lyrics("Explorer", "Justice", None, None, [provider],
                             source_id="src", diagnostics=diagnostics)
        assert result is not None
        assert result.type == LyricsType.WORD
        assert result.provider == "unison"
        assert diagnostics.is_empty()
        assert len(seen) == 2
        assert seen[0].url.params["v"] == "src"
        assert seen[1].url.params["song"] == "Explorer"
        assert seen[1].url.params["artist"] == "Justice"
        provider.close()


class TestFetchLyrics:
    """Bullet 8: format-driven classification + stash semantics."""

    def _fetch(self, data: dict, title="Explorer", artist="Justice"):
        provider = UnisonProvider({})
        _mock_client(provider, _sheet_handler(data))
        matches = provider.search(title, artist, None, None)
        assert len(matches) == 1
        lyrics = provider.fetch_lyrics(matches[0])
        provider.close()
        return lyrics

    def test_ttml_word_level_is_word(self):
        lyrics = self._fetch(_sheet(fmt="ttml", lyrics=TTML_WORD))
        assert lyrics is not None
        assert lyrics.type == LyricsType.WORD
        line = lyrics.lines[0]
        assert line.text == "We are explorers"
        assert line.words is not None and len(line.words) == 3
        assert line.words[0].start == 1.0
        assert line.words[0].end == 1.6
        assert line.start == 1.0 and line.end == 6.5

    def test_ttml_line_only_is_synced(self):
        lyrics = self._fetch(_sheet(fmt="ttml", lyrics=TTML_LINE_ONLY))
        assert lyrics is not None
        assert lyrics.type == LyricsType.SYNCED
        assert [line.text for line in lyrics.lines] == \
            ["first line", "second line"]
        assert all(not line.words for line in lyrics.lines)

    def test_lrc_format_is_synced(self):
        lyrics = self._fetch(_sheet(fmt="lrc", lyrics=LRC_SYNCED))
        assert lyrics is not None
        assert lyrics.type == LyricsType.SYNCED
        assert [line.text for line in lyrics.lines] == \
            ["Hello world", "Second line"]

    def test_unknown_format_is_plain(self):
        lyrics = self._fetch(_sheet(fmt="plain", lyrics="just words\nno time"))
        assert lyrics is not None
        assert lyrics.type == LyricsType.PLAIN

    def test_unparseable_sheet_is_none(self):
        lyrics = self._fetch(_sheet(fmt="ttml", lyrics="<tt><body>"))
        assert lyrics is None

    def test_empty_sheet_is_none(self):
        # _query already rejects empty lyrics at search time (see
        # TestNoMatchPosture); stash one directly to cover fetch's own guard.
        provider = UnisonProvider({})
        _mock_client(provider, _sheet_handler(_sheet()))
        provider._sheets["empty1"] = ({"song": "x"},
                                      _sheet(fmt="lrc", lyrics="   "))
        ghost = TrackMatch(provider="unison", external_id="empty1",
                           title="Explorer", artist="Justice")
        assert provider.fetch_lyrics(ghost) is None
        provider.close()

    def test_stash_miss_is_none(self):
        provider = UnisonProvider({})
        _mock_client(provider, _sheet_handler(_sheet()))
        ghost = TrackMatch(provider="unison", external_id="ghost",
                           title="Explorer", artist="Justice")
        assert provider.fetch_lyrics(ghost) is None
        provider.close()

    def test_fetch_pops_stash(self):
        provider = UnisonProvider({})
        _mock_client(provider, _sheet_handler(_sheet()))
        m = provider.search("Explorer", "Justice", None, None)[0]
        assert provider._sheets  # stashed by search
        provider.fetch_lyrics(m)
        assert provider._sheets == {}  # popped by fetch
        provider.close()


class TestAttribution:
    """Bullet 9: attribution attached for all formats, partial data handled."""

    def _attribution_for(self, data: dict):
        provider = UnisonProvider({})
        _mock_client(provider, _sheet_handler(data))
        m = provider.search("Explorer", "Justice", None, None)[0]
        lyrics = provider.fetch_lyrics(m)
        provider.close()
        assert lyrics is not None
        return lyrics.attribution

    def test_full_attribution(self):
        attr = self._attribution_for(_sheet())
        assert attr.source == "Unison (Better Lyrics)"
        assert attr.source == ATTRIBUTION_SOURCE
        assert attr.submitter == "Bob"
        assert attr.submitter_url == \
            "https://unison.betterlyrics.org/curator/k1"
        assert attr.page_url == \
            "https://unison.betterlyrics.org/song/Ugr4KKK_SqY"

    def test_attribution_on_lrc_and_plain_formats(self):
        for fmt, lyrics_text in (("lrc", LRC_SYNCED),
                                 ("plain", "just words")):
            attr = self._attribution_for(
                _sheet(fmt=fmt, lyrics=lyrics_text))
            assert attr.submitter == "Bob"
            assert attr.page_url == \
                "https://unison.betterlyrics.org/song/Ugr4KKK_SqY"

    def test_missing_submitter(self):
        attr = self._attribution_for(_sheet(submitter=None))
        assert attr.submitter is None
        assert attr.submitter_url is None
        assert attr.page_url == \
            "https://unison.betterlyrics.org/song/Ugr4KKK_SqY"

    def test_submitter_without_key_id(self):
        attr = self._attribution_for(
            _sheet(submitter={"keyId": "", "displayName": "Bob"}))
        assert attr.submitter == "Bob"
        assert attr.submitter_url is None

    def test_submitter_without_display_name(self):
        attr = self._attribution_for(
            _sheet(submitter={"keyId": "k1", "displayName": ""}))
        assert attr.submitter is None
        assert attr.submitter_url is None  # no submitter -> no curator URL

    def test_missing_video_id(self):
        attr = self._attribution_for(_sheet(video_id=None))
        assert attr.page_url is None
        assert attr.submitter == "Bob"

    def test_attribution_rendered_through_model(self):
        attr = self._attribution_for(_sheet())
        assert render_attribution(attr) == (
            "Unison (Better Lyrics) — submitted by Bob "
            "(https://unison.betterlyrics.org/curator/k1) — "
            "https://unison.betterlyrics.org/song/Ugr4KKK_SqY"
        )


class TestRenderAttribution:
    """Bullet 10: exact D5 strings."""

    U = "https://unison.betterlyrics.org"

    def test_full(self):
        attr = LyricsAttribution(
            source="Unison (Better Lyrics)", submitter="Bob",
            submitter_url=f"{self.U}/curator/k1",
            page_url=f"{self.U}/song/Ugr4KKK_SqY")
        assert render_attribution(attr) == (
            "Unison (Better Lyrics) — submitted by Bob "
            f"({self.U}/curator/k1) — {self.U}/song/Ugr4KKK_SqY"
        )

    def test_no_submitter(self):
        attr = LyricsAttribution(source="Unison (Better Lyrics)",
                                 page_url=f"{self.U}/song/Ugr4KKK_SqY")
        assert render_attribution(attr) == \
            f"Unison (Better Lyrics) — {self.U}/song/Ugr4KKK_SqY"

    def test_no_video_id(self):
        attr = LyricsAttribution(
            source="Unison (Better Lyrics)", submitter="Bob",
            submitter_url=f"{self.U}/curator/k1")
        assert render_attribution(attr) == \
            f"Unison (Better Lyrics) — submitted by Bob ({self.U}/curator/k1)"

    def test_neither(self):
        attr = LyricsAttribution(source="Unison (Better Lyrics)")
        assert render_attribution(attr) == "Unison (Better Lyrics)"

    def test_submitter_without_url(self):
        attr = LyricsAttribution(source="Unison (Better Lyrics)",
                                 submitter="Bob")
        assert render_attribution(attr) == \
            "Unison (Better Lyrics) — submitted by Bob"

    def test_none(self):
        assert render_attribution(None) == ""


class TestProviderConfig:
    """Bullet 11: D8 constants and registry wiring."""

    def test_d8_constants(self):
        provider = UnisonProvider({})
        try:
            assert provider.name == "unison"
            assert provider.min_interval == 2.0
            assert provider.timeout == 10.0
            assert provider.configured() is True
        finally:
            provider.close()

    def test_build_providers_includes_unison(self):
        providers = build_providers(["unison"])
        try:
            assert [p.name for p in providers] == ["unison"]
            assert isinstance(providers[0], UnisonProvider)
        finally:
            for p in providers:
                p.close()

    def test_default_order_has_unison_after_lrclib(self):
        from musicdwn.providers import DEFAULT_ORDER
        assert DEFAULT_ORDER == ["ytmusic", "lrcred", "lrclib", "unison",
                                 "kugou", "netease"]

    def test_sheet_payload_fields_are_stable_shape(self):
        # Guard the documented response shape (PROGRESS.md §2) used by tests.
        data = _sheet()
        assert data["id"] == 13529
        assert data["videoId"] == VIDEO_ID
        assert data["format"] == "ttml"
        assert data["submitter"] == SUBMITTER