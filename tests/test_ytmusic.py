"""Unit tests for the ytmusic provider's direct source-id path."""

from musicdwn.providers import find_lyrics
from musicdwn.providers.models import LyricsType
from musicdwn.providers.ytmusic import YtMusicProvider


class FakeYTMusic:
    def __init__(self, lyrics_text="first line\nsecond line",
                 browse_id="MPLYt_test") -> None:
        self.lyrics_text = lyrics_text
        self.browse_id = browse_id
        self.search_calls = 0
        self.watch_video_ids = []
        self.lyrics_browse_ids = []

    def search(self, query, limit=5):
        self.search_calls += 1
        return []

    def get_watch_playlist(self, videoId=None, limit=25):
        self.watch_video_ids.append(videoId)
        return {"lyrics": self.browse_id}

    def get_lyrics(self, browseId, timestamps=False):
        self.lyrics_browse_ids.append(browseId)
        return {"lyrics": self.lyrics_text, "hasTimestamps": False}


def test_source_id_skips_search_and_fetches_lyrics():
    provider = YtMusicProvider({})
    fake = FakeYTMusic()
    provider._yt = fake

    result = find_lyrics(
        "Pretty and Depressed", "PiNKII", None, 153.0, [provider],
        source_id="XFyoMu9K6ng")

    assert result is not None
    assert result.provider == "ytmusic"
    assert result.type == LyricsType.PLAIN
    assert "first line" in result.text
    assert fake.search_calls == 0
    assert fake.watch_video_ids == ["XFyoMu9K6ng"]
    assert fake.lyrics_browse_ids == ["MPLYt_test"]


def test_source_without_lyrics_browse_id_returns_none():
    provider = YtMusicProvider({})
    fake = FakeYTMusic()
    fake.browse_id = None
    provider._yt = fake

    assert provider.fetch_lyrics(provider.search_for_source(
        "vid", "t", "a", None, None)[0]) is None
    assert fake.lyrics_browse_ids == []


def test_without_source_id_falls_back_to_search():
    provider = YtMusicProvider({})
    fake = FakeYTMusic()
    provider._yt = fake

    find_lyrics("t", "a", None, None, [provider])

    assert fake.search_calls == 1
