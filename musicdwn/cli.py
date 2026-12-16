"""Command-line interface (typer).

Usage:
    musicdwn download <url> [--config FILE] [options]

CLI flags take precedence over the config file; the config file takes
precedence over defaults.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Optional

import typer

from . import __version__
from .config import Config, ConfigError, build_config
from .downloader import TrackDownload, download
from .embed import EmbedError, embed_lyrics, has_lyrics
from .metadata import ensure_metadata
from .normalize import normalize_track
from .providers import ProviderDiagnostics, build_providers, find_lyrics

log = logging.getLogger("musicdwn")

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Download music from YouTube Music and embed synchronized lyrics.",
)

# Exit codes
EXIT_OK = 0
EXIT_PARTIAL = 1   # some tracks finished without lyrics
EXIT_ERROR = 2     # download/embed failures or fatal configuration error


def _err(message: str) -> None:
    typer.secho(message, fg="red", err=True)


def _summary_line(index: int, total: int, track: TrackDownload,
                  lyrics_info: str, target: str) -> str:
    title = ""
    artist = ""
    if track.info is not None:
        title = str(track.info.get("title") or "?")
        artist = str(track.info.get("artist") or "")
    name = f"{artist} - {title}" if artist else title
    return f"[{index}/{total}] {name} | {lyrics_info} | {target}"


def _youtube_source_id(info: dict) -> Optional[str]:
    """Return the YouTube video id of a downloaded entry, if applicable."""
    video_id = info.get("id")
    if not isinstance(video_id, str) or not video_id:
        return None
    extractor = str(info.get("extractor_key") or info.get("ie_key") or "").lower()
    url = str(info.get("webpage_url") or info.get("original_url") or "")
    if extractor.startswith("youtube") or "youtube.com" in url or "youtu.be" in url:
        return video_id
    return None


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"musicdwn {__version__}")
        raise typer.Exit()


@app.callback()
def _root(
    version: bool = typer.Option(
        False, "--version", callback=_version_callback, is_eager=True,
        help="Show version and exit."),
) -> None:
    """musicdwn — YouTube Music downloader with lyrics embedding."""


@app.command("download")
def download_command(
    url: str = typer.Argument(..., help="YouTube Music track/album/playlist URL."),
    config: Optional[Path] = typer.Option(
        None, "--config", help="TOML config file (see musicdwn.example.toml)."),
    output: Optional[str] = typer.Option(
        None, "-o", "--output", help="Output directory (yt-dlp paths.home)."),
    outtmpl: Optional[str] = typer.Option(
        None, "-T", "--outtmpl",
        help="yt-dlp output template, e.g. '%(artist)s/%(title)s.%(ext)s'."),
    audio_format: Optional[str] = typer.Option(
        None, "-f", "--format", help="Audio format: opus | m4a | mp3."),
    cookies: Optional[str] = typer.Option(
        None, "--cookies", help="Path to Netscape cookies.txt for YouTube."),
    embed_mode: Optional[str] = typer.Option(
        None, "--embed-mode", help="metadata (tags, default) | sidecar (.lrc/.txt)."),
    provider: Optional[list[str]] = typer.Option(
        None, "--provider",
        help="Override the provider order (repeatable, in order)."),
    duration_tolerance: Optional[float] = typer.Option(
        None, "--duration-tolerance",
        help="Seconds of allowed duration mismatch for match disambiguation."),
    force: bool = typer.Option(
        False, "--force", help="Re-download even if already in the archive."),
    no_lyrics: bool = typer.Option(
        False, "--no-lyrics", help="Download only; skip the lyrics search."),
    log_level: Optional[str] = typer.Option(
        None, "--log-level",
        help="DEBUG | INFO | WARNING | ERROR | CRITICAL (default WARNING)."),
) -> None:
    """Download <url> and enrich it with lyrics from multiple providers."""
    try:
        cfg = build_config(
            config_path=config,
            output=output,
            outtmpl=outtmpl,
            audio_format=audio_format,
            cookies=cookies,
            embed_mode=embed_mode,
            log_level=log_level,
            providers=provider,
            duration_tolerance=duration_tolerance,
        )
    except ConfigError as exc:
        _err(f"configuration error: {exc}")
        raise typer.Exit(EXIT_ERROR) from None

    level = getattr(logging, cfg.log_level)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    # httpx logs every request at INFO; keep that noise out unless debugging.
    noisy_level = level if level <= logging.DEBUG else logging.WARNING
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(noisy_level)
    log.debug(
        "effective config: output_dir=%s outtmpl=%r format=%s embed_mode=%s "
        "providers=%s log_level=%s duration_tolerance=%s cookies=%s",
        cfg.output_dir, cfg.outtmpl, cfg.audio_format, cfg.embed_mode,
        cfg.provider_order, cfg.log_level, cfg.duration_tolerance,
        "set" if cfg.cookies else "none")

    results, error = download(cfg, url, force=force)
    if error is not None:
        _err(f"download failed: {error}")
        raise typer.Exit(EXIT_ERROR)
    if not results:
        _err("no entries found for the given URL")
        raise typer.Exit(EXIT_ERROR)

    providers = [] if no_lyrics else build_providers(cfg.provider_order)
    diagnostics = None if no_lyrics else ProviderDiagnostics()
    lyrics_cache: dict = {}

    total = len(results)
    n_downloaded = n_skipped = n_failed = n_no_lyrics = n_embedded = 0
    try:
        for index, track in enumerate(results, start=1):
            if track.status == "failed":
                n_failed += 1
                typer.secho(_summary_line(
                    index, total, track,
                    f"FAILED: {track.error or '?'}", str(track.filepath or "")),
                    fg="red")
                continue
            if track.status == "skipped":
                n_skipped += 1
                # Backfill tags on files downloaded before metadata writing
                # existed (or by other tools); tagged files are left alone.
                if track.filepath:
                    ensure_metadata(track.filepath, track.info or {},
                                    overwrite=False)
                if no_lyrics:
                    typer.echo(_summary_line(
                        index, total, track,
                        "skipped (already downloaded, lyrics skipped)",
                        str(track.filepath or "")))
                    continue
                if track.filepath and has_lyrics(track.filepath):
                    lyric_note = "lyrics present"
                else:
                    lyric_note = "no lyrics"
                    n_no_lyrics += 1
                typer.echo(_summary_line(
                    index, total, track, f"skipped (already downloaded, {lyric_note})",
                    track.filepath))
                continue

            n_downloaded += 1
            assert track.info is not None and track.filepath is not None
            # Descriptive tags + cover art: independent of the lyrics mode.
            ensure_metadata(track.filepath, track.info, overwrite=True)
            meta = {
                "title": str(track.info.get("title") or ""),
                "artist": str(track.info.get("artist") or ""),
                "album": track.info.get("album"),
                "duration": track.info.get("duration"),
            }
            if no_lyrics:
                # No lyric inspection/counting at all in --no-lyrics mode.
                typer.echo(_summary_line(
                    index, total, track, "lyrics: skipped (--no-lyrics)",
                    track.filepath))
                continue

            # Normalize BEFORE any provider query; keep raw values for the
            # filename template and logging.
            norm = normalize_track(meta["title"], meta["artist"])
            log.debug("raw=%r/%r cleaned=%r/%r",
                      meta["title"], meta["artist"], norm.title, norm.artist)
            lyrics = find_lyrics(
                norm.title, norm.artist, meta["album"], meta["duration"],
                providers, tolerance=cfg.duration_tolerance,
                source_id=_youtube_source_id(track.info),
                cache=lyrics_cache, diagnostics=diagnostics)
            if lyrics is None:
                n_no_lyrics += 1
                typer.secho(_summary_line(
                    index, total, track, "lyrics: not found",
                    track.filepath), fg="yellow")
                continue

            try:
                sidecar = embed_lyrics(track.filepath, lyrics, cfg.embed_mode)
            except EmbedError as exc:
                n_failed += 1
                typer.secho(_summary_line(
                    index, total, track, f"EMBED FAILED: {exc}",
                    track.filepath), fg="red")
                continue
            n_embedded += 1
            target = sidecar if sidecar is not None else track.filepath
            typer.echo(_summary_line(
                index, total, track,
                f"lyrics: {lyrics.type.label} ({lyrics.provider}) "
                f"→ {cfg.embed_mode}",
                target))
    finally:
        for p in providers:
            try:
                p.close()
            except Exception as exc:
                log.warning("provider %s close failed: %s", p.name, exc)

    if diagnostics is not None and not diagnostics.is_empty():
        typer.secho(f"Provider issues: {diagnostics.summary()}", fg="yellow")

    typer.echo(
        f"\nSummary: {total} entr{'y' if total == 1 else 'ies'} — "
        f"{n_downloaded} downloaded, {n_skipped} skipped, "
        f"{n_embedded} with lyrics, {n_no_lyrics} without lyrics, "
        f"{n_failed} failed.")

    if n_failed or n_downloaded == 0 and n_skipped == 0:
        raise typer.Exit(EXIT_ERROR)
    if no_lyrics:
        raise typer.Exit(EXIT_OK)
    if n_no_lyrics:
        raise typer.Exit(EXIT_PARTIAL)
    raise typer.Exit(EXIT_OK)


def main(argv: Optional[list[str]] = None) -> None:
    """Console-script entry point."""
    args = list(sys.argv[1:] if argv is None else argv)
    app(args)


if __name__ == "__main__":  # pragma: no cover
    main()
