"""Downloader archive tests: stale entries are pruned and re-downloaded."""

from pathlib import Path

import musicdwn.downloader as downloader
from musicdwn.config import Config


def _fake_ydl_class(info: dict, downloads: list[str]):
    class FakeYDL:
        def __init__(self, opts):
            self.opts = opts
            self.archive = set()
            archive_path = opts.get("download_archive")
            if archive_path and Path(archive_path).exists():
                self.archive = set(
                    Path(archive_path).read_text(encoding="utf-8").splitlines())

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def extract_info(self, url, download=False):
            return info

        def prepare_filename(self, entry):
            return entry["_path"]

        def process_ie_result(self, entry, download=True):
            path = Path(entry["_path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"audio")
            downloads.append(entry["id"])
            archive_path = self.opts.get("download_archive")
            if archive_path:
                with Path(archive_path).open("a", encoding="utf-8") as fh:
                    fh.write(f"youtube {entry['id']}\n")
                self.archive.add(f"youtube {entry['id']}")
            return {
                **entry,
                "requested_downloads": [{"filepath": str(path)}],
            }

    return FakeYDL


def _entry(tmp_path: Path, video_id: str = "R00") -> dict:
    return {
        "id": video_id,
        "extractor_key": "Youtube",
        "title": "Only Game in Town",
        "artist": "mekaloton",
        "_path": str(tmp_path / "mekaloton" / "Only Game in Town.opus"),
    }


def test_stale_archive_entry_is_removed_and_redownloaded(
        tmp_path, monkeypatch):
    info = _entry(tmp_path)
    cfg = Config(output_dir=tmp_path)
    cfg.archive_path.write_text(
        "youtube OTHER\nyoutube R00\n", encoding="utf-8")
    downloads: list[str] = []
    monkeypatch.setattr(
        downloader.yt_dlp, "YoutubeDL", _fake_ydl_class(info, downloads))

    results, error = downloader.download(cfg, "https://example.com/watch?v=R00")

    assert error is None
    assert len(results) == 1
    assert results[0].status == "downloaded"
    assert results[0].filepath == Path(info["_path"])
    assert downloads == ["R00"]
    assert cfg.archive_path.read_text(encoding="utf-8").splitlines() == [
        "youtube OTHER", "youtube R00"]


def test_existing_archived_file_is_still_skipped(tmp_path, monkeypatch):
    info = _entry(tmp_path)
    path = Path(info["_path"])
    path.parent.mkdir(parents=True)
    path.write_bytes(b"audio")
    cfg = Config(output_dir=tmp_path)
    cfg.archive_path.write_text("youtube R00\n", encoding="utf-8")
    downloads: list[str] = []
    monkeypatch.setattr(
        downloader.yt_dlp, "YoutubeDL", _fake_ydl_class(info, downloads))

    results, error = downloader.download(cfg, "https://example.com/watch?v=R00")

    assert error is None
    assert len(results) == 1
    assert results[0].status == "skipped"
    assert results[0].filepath == path
    assert downloads == []
    assert cfg.archive_path.read_text(encoding="utf-8") == "youtube R00\n"


def test_archive_rewrite_failure_still_redownloads(
        tmp_path, monkeypatch):
    info = _entry(tmp_path)
    cfg = Config(output_dir=tmp_path)
    cfg.archive_path.write_text("youtube R00\n", encoding="utf-8")
    downloads: list[str] = []
    monkeypatch.setattr(
        downloader.yt_dlp, "YoutubeDL", _fake_ydl_class(info, downloads))
    monkeypatch.setattr(
        downloader, "_remove_archive_ids", lambda path, ids: False)

    results, error = downloader.download(cfg, "https://example.com/watch?v=R00")

    assert error is None
    assert results[0].status == "downloaded"
    assert downloads == ["R00"]
    assert Path(info["_path"]).exists()


def test_force_records_archive_entry_on_fresh_output_dir(
        tmp_path, monkeypatch):
    """--force on a fresh dir downloads, records the archive, and the
    following normal run skips the track instead of re-downloading."""
    info = _entry(tmp_path)
    cfg = Config(output_dir=tmp_path)
    assert not cfg.archive_path.exists()
    downloads: list[str] = []
    monkeypatch.setattr(
        downloader.yt_dlp, "YoutubeDL", _fake_ydl_class(info, downloads))

    results, error = downloader.download(
        cfg, "https://example.com/watch?v=R00", force=True)

    assert error is None
    assert len(results) == 1
    assert results[0].status == "downloaded"
    assert results[0].filepath == Path(info["_path"])
    assert Path(info["_path"]).exists()
    assert cfg.archive_path.exists()
    assert cfg.archive_path.read_text(encoding="utf-8").splitlines() == [
        "youtube R00"]

    # Second run, normal mode: the recorded entry makes it skip.
    results, error = downloader.download(
        cfg, "https://example.com/watch?v=R00", force=False)

    assert error is None
    assert len(results) == 1
    assert results[0].status == "skipped"
    assert results[0].filepath == Path(info["_path"])
    assert downloads == ["R00"]


def test_force_redownloads_without_duplicating_archive_line(
        tmp_path, monkeypatch):
    """--force re-downloads an archived track and leaves exactly one
    archive line for it afterwards."""
    info = _entry(tmp_path)
    path = Path(info["_path"])
    path.parent.mkdir(parents=True)
    path.write_bytes(b"audio")
    cfg = Config(output_dir=tmp_path)
    cfg.archive_path.write_text("youtube R00\n", encoding="utf-8")
    downloads: list[str] = []
    monkeypatch.setattr(
        downloader.yt_dlp, "YoutubeDL", _fake_ydl_class(info, downloads))

    results, error = downloader.download(
        cfg, "https://example.com/watch?v=R00", force=True)

    assert error is None
    assert len(results) == 1
    assert results[0].status == "downloaded"
    assert downloads == ["R00"]
    lines = cfg.archive_path.read_text(encoding="utf-8").splitlines()
    assert lines.count("youtube R00") == 1


def test_entry_metadata_joins_list_artist():
    meta = downloader.entry_metadata({
        "title": "Song", "artist": ["A", "B"], "album": "Alb",
        "duration": 123.5})
    assert meta == {"title": "Song", "artist": "A, B", "album": "Alb",
                    "duration": 123.5}


def test_entry_metadata_empty_artist_becomes_empty_string():
    meta = downloader.entry_metadata({"title": "Song", "artist": []})
    assert meta["artist"] == ""
    assert meta["title"] == "Song"
