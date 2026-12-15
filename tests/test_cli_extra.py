"""CLI behavior tests: --no-lyrics, shutdown, diagnostics, run cache."""

import logging
from pathlib import Path

import pytest
from typer.testing import CliRunner

import musicdwn.cli as cli
from musicdwn.cli import app
from musicdwn.downloader import TrackDownload
from musicdwn.providers.base import Provider, ProviderError
from musicdwn.providers.models import Lyrics, LyricsLine, LyricsType, TrackMatch


def _track(tmp_path, status="downloaded", name="song.opus", title="Song",
           artist="Artist"):
    return TrackDownload(
        info={"title": title, "artist": artist},
        filepath=tmp_path / name,
        status=status,
    )


class TestNoLyrics:
    def test_fresh_download_no_lyrics_exits_zero_and_counts_none(
            self, tmp_path, monkeypatch):
        track = _track(tmp_path)
        monkeypatch.setattr(
            cli, "download",
            lambda cfg, url, force=False: ([track], None))
        monkeypatch.setattr(cli, "ensure_metadata", lambda *a, **k: True)

        def forbidden(*args, **kwargs):
            raise AssertionError("lyrics path must not run with --no-lyrics")

        monkeypatch.setattr(cli, "has_lyrics", forbidden)
        monkeypatch.setattr(cli, "build_providers", forbidden)
        monkeypatch.setattr(cli, "find_lyrics", forbidden)

        result = CliRunner().invoke(
            app, ["download", "https://example.com", "--no-lyrics"])
        assert result.exit_code == 0
        assert "lyrics: skipped (--no-lyrics)" in result.output
        assert (
            "1 entry — 1 downloaded, 0 skipped, 0 with lyrics, "
            "0 without lyrics, 0 failed." in result.output)

    def test_skipped_rerun_no_lyrics_does_not_inspect_or_fail(
            self, tmp_path, monkeypatch):
        track = _track(tmp_path, status="skipped")
        monkeypatch.setattr(
            cli, "download",
            lambda cfg, url, force=False: ([track], None))
        monkeypatch.setattr(cli, "ensure_metadata", lambda *a, **k: True)

        def forbidden(*args, **kwargs):
            raise AssertionError("has_lyrics must not be called")

        monkeypatch.setattr(cli, "has_lyrics", forbidden)
        result = CliRunner().invoke(
            app, ["download", "https://example.com", "--no-lyrics"])
        assert result.exit_code == 0
        assert "skipped (already downloaded, lyrics skipped)" in result.output
        assert (
            "1 entry — 0 downloaded, 1 skipped, 0 with lyrics, "
            "0 without lyrics, 0 failed." in result.output)


def test_debug_config_log_does_not_leak_cookie_path(
        tmp_path, monkeypatch, caplog):
    cookie = tmp_path / "supersecret_cookies.txt"
    cookie.write_text("# cookies\n", encoding="utf-8")
    track = _track(tmp_path, status="skipped")
    monkeypatch.setattr(
        cli, "download", lambda cfg, url, force=False: ([track], None))
    monkeypatch.setattr(cli, "ensure_metadata", lambda *a, **k: True)
    caplog.set_level(logging.DEBUG)
    result = CliRunner().invoke(
        app, ["download", "https://example.com", "--no-lyrics",
              "--log-level", "DEBUG", "--cookies", str(cookie)])
    assert result.exit_code == 0
    assert "cookies=set" in caplog.text
    assert "supersecret_cookies" not in caplog.text
    assert "supersecret_cookies" not in result.output


class _BrokenCloseProvider:
    name = "closer"

    def close(self):
        raise RuntimeError("close boom")


def test_provider_close_failure_does_not_skip_summary(
        tmp_path, monkeypatch):
    track = _track(tmp_path)
    monkeypatch.setattr(
        cli, "download", lambda cfg, url, force=False: ([track], None))
    monkeypatch.setattr(cli, "ensure_metadata", lambda *a, **k: True)
    monkeypatch.setattr(
        cli, "build_providers", lambda order: [_BrokenCloseProvider()])
    monkeypatch.setattr(cli, "find_lyrics", lambda *a, **k: None)
    result = CliRunner().invoke(
        app, ["download", "https://example.com"])
    assert result.exit_code == 1
    assert "Summary:" in result.output
    assert "without lyrics" in result.output


class _FailingSearchProvider(Provider):
    name = "broken"

    def __init__(self):
        super().__init__({})
        self.min_interval = 0

    def search(self, title, artist, album, duration):
        raise ProviderError("boom")

    def fetch_lyrics(self, match):
        return None


def test_provider_failure_diagnostics_reported(tmp_path, monkeypatch):
    track = _track(tmp_path)
    monkeypatch.setattr(
        cli, "download", lambda cfg, url, force=False: ([track], None))
    monkeypatch.setattr(cli, "ensure_metadata", lambda *a, **k: True)
    monkeypatch.setattr(
        cli, "build_providers", lambda order: [_FailingSearchProvider()])
    result = CliRunner().invoke(
        app, ["download", "https://example.com"])
    assert result.exit_code == 1
    assert "Provider issues:" in result.output
    assert "broken" in result.output
    assert "boom" in result.output


class _CountingProvider(Provider):
    name = "counter"

    def __init__(self):
        super().__init__({})
        self.min_interval = 0
        self.search_calls = 0
        self.fetch_calls = 0

    def search(self, title, artist, album, duration):
        self.search_calls += 1
        return [TrackMatch(
            provider=self.name, external_id="same-id", title=title,
            artist=artist, duration=duration, score=1.0)]

    def fetch_lyrics(self, match):
        self.fetch_calls += 1
        return Lyrics(
            type=LyricsType.SYNCED, provider=self.name,
            lines=[LyricsLine(start=1.0, text="cached line")])


def test_run_scoped_cache_reused_across_tracks(tmp_path, monkeypatch):
    provider = _CountingProvider()
    tracks = [
        _track(tmp_path, name="one.opus"),
        _track(tmp_path, name="two.opus"),
    ]
    monkeypatch.setattr(
        cli, "download", lambda cfg, url, force=False: (tracks, None))
    monkeypatch.setattr(cli, "ensure_metadata", lambda *a, **k: True)
    monkeypatch.setattr(cli, "build_providers", lambda order: [provider])
    monkeypatch.setattr(cli, "embed_lyrics", lambda *a, **k: None)
    result = CliRunner().invoke(
        app, ["download", "https://example.com"])
    assert result.exit_code == 0
    assert provider.search_calls == 2
    assert provider.fetch_calls == 1
    assert "2 entries — 2 downloaded, 0 skipped, 2 with lyrics" in result.output
