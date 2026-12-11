"""Unit tests for the provider priority logic (strict type priority)."""

from typing import Optional

from musicdwn.providers import find_lyrics
from musicdwn.providers.base import Provider, ProviderError
from musicdwn.providers.models import Lyrics, LyricsLine, LyricsType, TrackMatch


def _lyrics(lyrics_type: LyricsType, provider: str = "fake") -> Lyrics:
    return Lyrics(
        type=lyrics_type, provider=provider,
        lines=[LyricsLine(start=1.0, text=f"{provider} {lyrics_type.label}")],
    )


class FakeProvider(Provider):
    def __init__(self, name: str, lyrics_type: Optional[LyricsType],
                 duration: Optional[float] = None,
                 raises: Optional[Exception] = None) -> None:
        super().__init__({})
        self.name = name
        self._lyrics_type = lyrics_type
        self._duration = duration
        self._raises = raises
        self.search_calls = 0

    def search(self, title, artist, album, duration):
        self.search_calls += 1
        if self._raises:
            raise self._raises
        if self._lyrics_type is None:
            return []
        return [TrackMatch(
            provider=self.name, external_id="x", title=title, artist=artist,
            duration=self._duration, score=1.0)]

    def fetch_lyrics(self, match):
        if self._lyrics_type is None:
            return None
        return _lyrics(self._lyrics_type, self.name)


class TestTypePriority:
    def test_word_wins_regardless_of_provider_order(self):
        """A plain-only provider listed first must not stop the word search."""
        plain = FakeProvider("plain-first", LyricsType.PLAIN)
        word = FakeProvider("word-second", LyricsType.WORD)
        result = find_lyrics("t", "a", None, 100.0, [plain, word])
        assert result is not None
        assert result.type == LyricsType.WORD
        assert result.provider == "word-second"

    def test_synced_beats_plain(self):
        plain = FakeProvider("plain", LyricsType.PLAIN)
        synced = FakeProvider("synced", LyricsType.SYNCED)
        result = find_lyrics("t", "a", None, 100.0, [plain, synced])
        assert result.type == LyricsType.SYNCED
        assert result.provider == "synced"

    def test_first_provider_of_wanted_type_wins(self):
        first = FakeProvider("first", LyricsType.WORD)
        second = FakeProvider("second", LyricsType.WORD)
        result = find_lyrics("t", "a", None, 100.0, [first, second])
        assert result.provider == "first"

    def test_never_mixes_types(self):
        """A provider offering only PLAIN lyrics is rejected while WORD/SYNCED
        are still being sought, and only accepted at the PLAIN level."""
        mixed = FakeProvider("mixed", LyricsType.PLAIN)
        result = find_lyrics("t", "a", None, 100.0, [mixed])
        assert result is not None
        assert result.type == LyricsType.PLAIN

    def test_plain_provider_rejected_at_synced_level(self):
        """When SYNCED is sought, a provider returning PLAIN lyrics is skipped;
        the SYNCED provider later in the list wins."""
        plainy = FakeProvider("plainy", LyricsType.PLAIN)
        synced = FakeProvider("synced", LyricsType.SYNCED)
        result = find_lyrics("t", "a", None, 100.0, [plainy, synced])
        assert result.type == LyricsType.SYNCED
        assert result.provider == "synced"

    def test_all_providers_tried_before_fallback(self):
        word_provider = FakeProvider("word", LyricsType.WORD)
        plain_provider = FakeProvider("plain", LyricsType.PLAIN)
        # No word provider → SYNCED none → PLAIN found.
        result = find_lyrics("t", "a", None, 100.0, [word_provider, plain_provider])
        # word_provider returns WORD lyrics, so it wins at the WORD level.
        assert result.type == LyricsType.WORD

    def test_falls_through_to_plain_when_no_better(self):
        p1 = FakeProvider("p1", None)   # no lyrics at all
        p2 = FakeProvider("p2", LyricsType.PLAIN)
        result = find_lyrics("t", "a", None, 100.0, [p1, p2])
        assert result.type == LyricsType.PLAIN

    def test_returns_none_when_nothing_found(self):
        p = FakeProvider("p", None)
        assert find_lyrics("t", "a", None, 100.0, [p]) is None


class TestProviderFailures:
    def test_broken_provider_is_skipped(self):
        broken = FakeProvider("broken", None, raises=ProviderError("boom"))
        working = FakeProvider("working", LyricsType.SYNCED)
        result = find_lyrics("t", "a", None, 100.0, [broken, working])
        assert result is not None
        assert result.provider == "working"

    def test_search_exception_does_not_abort(self):
        broken = FakeProvider("broken", None, raises=RuntimeError("network"))
        result = find_lyrics("t", "a", None, 100.0, [broken])
        assert result is None


class TestDurationMatching:
    def test_candidate_outside_tolerance_is_dropped(self):
        near = FakeProvider("near", LyricsType.WORD, duration=101.0)
        far = FakeProvider("far", LyricsType.WORD, duration=300.0)
        # "near" is listed second but the far one is out of tolerance.
        result = find_lyrics("t", "a", None, 100.0, [far, near], tolerance=10.0)
        assert result.provider == "near"

    def test_unknown_track_duration_keeps_candidates(self):
        p = FakeProvider("p", LyricsType.WORD, duration=300.0)
        result = find_lyrics("t", "a", None, None, [p])
        assert result is not None
