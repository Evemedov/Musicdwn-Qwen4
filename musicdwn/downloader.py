"""Audio downloading from YouTube Music via the yt-dlp *library*.

Path/filename building is delegated entirely to yt-dlp (``paths`` +
``outtmpl``) so behavior matches yt-dlp semantics exactly — including ``%``
escaping, restricted filenames and path sanitization.  Idempotency is handled
with a yt-dlp download archive; ``--force`` bypasses it for the current run
but still records the downloaded entries.

The download runs in two passes over two :class:`yt_dlp.YoutubeDL` instances:

1. **Metadata pass** — an instance *without* the download archive resolves the
   whole URL once (``extract_info(url, download=False)``).  The archive must
   be absent here because yt-dlp's ``extract_info`` returns ``None`` for URLs
   whose video is already archived, and playlist handling drops archived
   entries from the result set — both would hide tracks from the summary.
2. **Download pass** — an instance *with* the archive downloads each entry
   not yet archived via ``process_ie_result``; yt-dlp records every
   successful download in the archive itself.  Under ``--force`` the current
   entries' archive IDs are forgotten first, so they are re-downloaded and
   recorded again.

Every format goes through ``FFmpegExtractAudio`` so the final container is
always one mutagen can read (``.opus`` / ``.m4a`` / ``.mp3``), never ``.webm``.
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import yt_dlp

from .config import Config

log = logging.getLogger(__name__)


@dataclass
class TrackDownload:
    """Outcome of processing one playlist/video entry."""

    info: Optional[dict[str, Any]]
    filepath: Optional[Path]
    status: str  # downloaded | skipped | failed
    error: Optional[str] = None


def _detect_js_runtimes() -> dict[str, dict[str, Any]]:
    """Enable whatever JS runtime yt-dlp can use for YouTube challenges."""
    runtimes: dict[str, dict[str, Any]] = {}
    for name in ("deno", "node", "bun"):
        if shutil.which(name):
            runtimes[name] = {}
    return runtimes


def build_opts(cfg: Config, use_archive: bool = True) -> dict[str, Any]:
    """Translate our config into yt-dlp options.

    ``use_archive`` controls only the download-archive option; everything
    else (paths, templates, format, cookies, JS runtime) is identical between
    the metadata and download instances.
    """
    opts: dict[str, Any] = {
        "format": "bestaudio/best",
        # Delegate path building to yt-dlp (yt-dlp -o semantics):
        "paths": {"home": str(cfg.output_dir)},
        "outtmpl": {"default": cfg.outtmpl},
        "ignoreerrors": True,        # one broken track must not kill a playlist
        "quiet": True,
        "no_warnings": False,
        "noprogress": True,
        "js_runtimes": _detect_js_runtimes(),
        # Required by current YouTube for signature/n-challenge solving:
        "remote_components": ["ejs:github"],
    }
    if cfg.cookies is not None:
        opts["cookiefile"] = str(cfg.cookies)
    if use_archive:
        # Idempotent downloads: skip tracks already recorded in the archive.
        opts["download_archive"] = str(cfg.archive_path)
    codec = {"opus": "opus", "m4a": "aac", "mp3": "mp3"}[cfg.audio_format]
    pp: dict[str, Any] = {"key": "FFmpegExtractAudio", "preferredcodec": codec}
    if cfg.audio_format in ("mp3", "m4a"):
        pp["preferredquality"] = "0"
    opts["postprocessors"] = [pp]
    return opts


def _load_archive_ids(path: Path) -> set[str]:
    """Read the yt-dlp download archive into a set of exact ID lines."""
    if not path.exists():
        return set()
    ids: set[str] = set()
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line:
                ids.add(line)
    except OSError as exc:
        log.warning("cannot read download archive %s: %s", path, exc)
    return ids


def _archive_id(entry: dict[str, Any]) -> Optional[str]:
    """Mirror of yt-dlp's ``make_archive_id`` for an already-extracted entry."""
    ie_key = entry.get("extractor_key") or entry.get("ie_key")
    video_id = entry.get("id")
    if not ie_key or not video_id:
        return None
    return f"{str(ie_key).lower()} {video_id}"


def _stale_archive_ids(ydl: yt_dlp.YoutubeDL, entries: list[Optional[dict[str, Any]]],
                       archive_ids: set[str], cfg: Config) -> set[str]:
    """Archive IDs whose expected output file no longer exists on disk."""
    stale: set[str] = set()
    for entry in entries:
        if entry is None:
            continue
        archive_id = _archive_id(entry)
        if (archive_id is not None and archive_id in archive_ids
                and _expected_path(ydl, entry, cfg) is None):
            stale.add(archive_id)
    return stale


def _remove_archive_ids(path: Path, ids: set[str]) -> bool:
    """Atomically rewrite the download archive without ``ids``."""
    if not ids:
        return True
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        log.warning("cannot read download archive %s: %s", path, exc)
        return False
    kept = [line for line in lines if line.strip() not in ids]
    if len(kept) == len(lines):
        return True

    tmp_name: Optional[str] = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            if kept:
                fh.write("\n".join(kept) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        try:
            shutil.copystat(path, tmp_name)
        except OSError:  # pragma: no cover - permissions are best effort
            pass
        os.replace(tmp_name, path)
        tmp_name = None
        return True
    except OSError as exc:
        log.warning("cannot update download archive %s: %s", path, exc)
        return False
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _forget_archive_ids(ydl: yt_dlp.YoutubeDL, ids: set[str]) -> None:
    """Drop ``ids`` from yt-dlp's in-memory archive so they are re-downloaded."""
    archive = getattr(ydl, "archive", None)
    if archive is None:
        return
    try:
        archive.difference_update(ids)
    except AttributeError:  # pragma: no cover - future yt-dlp archive types
        for archive_id in ids:
            try:
                archive.discard(archive_id)
            except Exception:
                pass


def _expected_path(ydl: yt_dlp.YoutubeDL, entry: dict[str, Any],
                   cfg: Config) -> Optional[Path]:
    """Locate the on-disk file for an entry without downloading it.

    ``prepare_filename`` uses the *raw* format extension (e.g. ``.webm``);
    because every format is post-processed with FFmpegExtractAudio the final
    container always matches the configured format, so both candidates are
    checked.
    """
    try:
        raw = ydl.prepare_filename(entry)
    except Exception:  # pragma: no cover - defensive
        return None
    for candidate in (Path(raw), Path(raw).with_suffix(f".{cfg.audio_format}")):
        if candidate.exists():
            return candidate
    return None


def _classify_processed(ydl: yt_dlp.YoutubeDL, entry: dict[str, Any],
                        processed: Optional[dict[str, Any]],
                        cfg: Config) -> TrackDownload:
    """Turn a ``process_ie_result`` outcome into a :class:`TrackDownload`."""
    if processed is None:
        fp = _expected_path(ydl, entry, cfg)
        if fp is not None:
            return TrackDownload(entry, fp, "skipped")
        return TrackDownload(entry, None, "failed", "not downloaded")
    requested = processed.get("requested_downloads") or []
    filepath = requested[-1].get("filepath") if requested else None
    if filepath:
        return TrackDownload(processed, Path(filepath), "downloaded")
    # No filepath: skipped by yt-dlp after our pre-check (e.g. duplicate
    # entries within one playlist) or genuinely failed.
    fp = _expected_path(ydl, processed, cfg)
    if fp is not None:
        return TrackDownload(processed, fp, "skipped")
    return TrackDownload(
        processed, None, "failed",
        processed.get("_status") or "not downloaded")


def entry_metadata(info: dict[str, Any]) -> dict[str, Any]:
    """Pull the fields we need for normalization and lyrics search.

    ``artist`` may arrive as a list/tuple (e.g. multiple credited artists);
    it is joined with ``", "`` so a Python list repr can never leak into
    normalization, provider searches or summaries.  ``album``/``duration``
    are converted to ``str``/``float`` (or ``None`` when absent).
    """
    artist = info.get("artist")
    if isinstance(artist, (list, tuple)):
        artist = ", ".join(str(a) for a in artist if a)
    return {
        "title": str(info.get("title") or ""),
        "artist": str(artist or "") if artist else "",
        "album": str(info.get("album") or "") or None,
        "duration": float(info["duration"]) if info.get("duration") else None,
    }


def download(cfg: Config, url: str, force: bool = False
             ) -> tuple[list[TrackDownload], Optional[str]]:
    """Download ``url`` (track/album/playlist) and report per-entry results.

    Returns ``(results, error)``; ``error`` is set only when the whole run
    failed (bad URL, network outage, ...).  Individual entry failures are
    reported through :attr:`TrackDownload.status` instead.
    """
    try:
        try:
            cfg.output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return [], f"cannot create output directory {cfg.output_dir}: {exc}"
        archive_ids: set[str] = _load_archive_ids(cfg.archive_path)
        # Metadata pass: no archive, so every entry (even archived ones) is
        # visible with full metadata for the per-track summary.
        with yt_dlp.YoutubeDL(build_opts(cfg, use_archive=False)) as meta_ydl, \
                yt_dlp.YoutubeDL(build_opts(cfg, use_archive=True)) as dl_ydl:
            data = meta_ydl.extract_info(url, download=False)
            if data is None:
                return [], "yt-dlp returned no data"
            if data.get("_type") == "playlist":
                entries = list(data.get("entries") or [])
            else:
                entries = [data]

            if not force and archive_ids:
                stale = _stale_archive_ids(meta_ydl, entries, archive_ids, cfg)
                if stale:
                    log.warning(
                        "download archive references missing file(s); "
                        "re-downloading: %s", ", ".join(sorted(stale)))
                    _remove_archive_ids(cfg.archive_path, stale)
                    archive_ids.difference_update(stale)
                    # The download instance preloaded the archive in its
                    # constructor; forget stale ids even if the file rewrite
                    # failed so this run still re-downloads them.
                    _forget_archive_ids(dl_ydl, stale)

            if force:
                # Bypass the archive for this run only: drop the current
                # entries' ids from the archive file (prevents duplicate
                # lines once yt-dlp records the re-downloads) and from
                # yt-dlp's in-memory archive (so nothing is skipped), then
                # re-download everything.  ``record_download_archive()``
                # still writes the ids back because ``download_archive`` is
                # set on this instance.
                force_ids: set[str] = set()
                for entry in entries:
                    if entry is None:
                        continue
                    archive_id = _archive_id(entry)
                    if archive_id is not None:
                        force_ids.add(archive_id)
                _remove_archive_ids(cfg.archive_path, force_ids)
                _forget_archive_ids(dl_ydl, force_ids)
                # Every entry must be re-downloaded in force mode.
                archive_ids = set()

            results: list[TrackDownload] = []
            for entry in entries:
                if entry is None:
                    results.append(TrackDownload(None, None, "failed",
                                                 "extraction failed"))
                    continue
                if _archive_id(entry) in archive_ids:
                    fp = _expected_path(dl_ydl, entry, cfg)
                    if fp is not None:
                        results.append(TrackDownload(entry, fp, "skipped"))
                    else:
                        results.append(TrackDownload(
                            entry, None, "failed",
                            "in download archive but file is missing"))
                    continue
                # Download pass: this single entry, from already-resolved info.
                try:
                    processed = dl_ydl.process_ie_result(entry, download=True)
                except yt_dlp.utils.DownloadError as exc:
                    results.append(TrackDownload(entry, None, "failed", str(exc)))
                    continue
                except Exception as exc:  # pragma: no cover - defensive
                    results.append(TrackDownload(
                        entry, None, "failed", f"unexpected error: {exc}"))
                    continue
                results.append(_classify_processed(dl_ydl, entry, processed, cfg))
            return results, None
    except yt_dlp.utils.DownloadError as exc:
        return [], str(exc)
    except Exception as exc:  # pragma: no cover - defensive
        return [], f"unexpected downloader error: {exc}"
