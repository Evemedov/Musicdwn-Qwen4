"""Configuration: CLI flags > environment variables > TOML file > defaults.

The TOML file (path via ``--config``) covers output path/filename template,
format selection, cookies.txt, embedding mode, provider order, Subsonic /
Jellyfin / Plex credentials and logging level.  No secrets are hardcoded;
credentials may come from the config file or environment variables.
"""

from __future__ import annotations

import logging
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .providers import DEFAULT_ORDER

log = logging.getLogger(__name__)

#: Default output directory: ``musics/`` next to the package (repo root).
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parents[1] / "musics"

#: Default yt-dlp output template (artist subfolder, per spec).
DEFAULT_OUTTMPL = "%(artist)s/%(title)s.%(ext)s"

VALID_FORMATS = ("opus", "m4a", "mp3")
VALID_EMBED_MODES = ("metadata", "sidecar")
VALID_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


class ConfigError(ValueError):
    """Raised for invalid configuration values."""


@dataclass
class ServerConfig:
    """Credentials/endpoint for a media-server lyrics provider."""

    url: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    token: Optional[str] = None

    def as_dict(self) -> dict[str, Any]:
        return {k: v for k, v in {
            "url": self.url, "username": self.username,
            "password": self.password, "token": self.token,
        }.items() if v}


@dataclass
class Config:
    output_dir: Path = field(default_factory=lambda: DEFAULT_OUTPUT_DIR)
    outtmpl: str = DEFAULT_OUTTMPL
    audio_format: str = "opus"
    cookies: Optional[Path] = None
    embed_mode: str = "metadata"
    provider_order: list[str] = field(default_factory=lambda: list(DEFAULT_ORDER))
    log_level: str = "WARNING"
    duration_tolerance: float = 10.0
    subsonic: ServerConfig = field(default_factory=ServerConfig)
    jellyfin: ServerConfig = field(default_factory=ServerConfig)
    plex: ServerConfig = field(default_factory=ServerConfig)

    @property
    def archive_path(self) -> Path:
        """yt-dlp download archive used for idempotent downloads."""
        return self.output_dir / ".musicdwn_archive.txt"


def _env(name: str) -> Optional[str]:
    value = os.environ.get(name)
    return value if value not in (None, "") else None


def _resolve(base: Path, value: str | Path) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else (base / path).resolve()


def load_toml(path: Path) -> dict[str, Any]:
    """Parse a TOML config file; returns an empty dict when the file is absent."""
    if not path.exists():
        raise ConfigError(f"config file not found: {path}")
    try:
        with path.open("rb") as fh:
            return tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {path}: {exc}") from exc


def _server_from_section(section: dict[str, Any],
                         env_prefix: str) -> ServerConfig:
    return ServerConfig(
        url=_env(f"{env_prefix}_URL") or section.get("url"),
        username=_env(f"{env_prefix}_USERNAME") or section.get("username"),
        password=_env(f"{env_prefix}_PASSWORD") or section.get("password"),
        token=_env(f"{env_prefix}_TOKEN") or section.get("token")
        or section.get("api_key"),
    )


def build_config(
    config_path: Optional[Path] = None,
    *,
    output: Optional[str] = None,
    outtmpl: Optional[str] = None,
    audio_format: Optional[str] = None,
    cookies: Optional[str] = None,
    embed_mode: Optional[str] = None,
    log_level: Optional[str] = None,
    providers: Optional[list[str]] = None,
    duration_tolerance: Optional[float] = None,
) -> Config:
    """Build the effective configuration with CLI > env > file > defaults.

    Relative paths in the config file (and CLI) are resolved against the
    config file's directory (or the CWD when no config file is used).
    """
    file_data: dict[str, Any] = {}
    base_dir = Path.cwd()
    if config_path is not None:
        file_data = load_toml(config_path)
        base_dir = config_path.resolve().parent

    general = file_data.get("general", {}) or {}
    provider_section = file_data.get("providers", {}) or {}

    cfg = Config()

    # --- output dir / template ---------------------------------------
    output_value = output or _env("MUSICDWN_OUTPUT_DIR") or general.get("output_dir")
    if output_value:
        cfg.output_dir = _resolve(base_dir, output_value)
    tmpl_value = outtmpl or _env("MUSICDWN_OUTTMPL") or general.get("outtmpl")
    if tmpl_value:
        cfg.outtmpl = str(tmpl_value)

    # --- format -------------------------------------------------------
    fmt = audio_format or _env("MUSICDWN_FORMAT") or general.get("format")
    if fmt:
        fmt = str(fmt).lower()
        if fmt not in VALID_FORMATS:
            raise ConfigError(
                f"invalid format {fmt!r}; expected one of {VALID_FORMATS}")
        cfg.audio_format = fmt

    # --- cookies ------------------------------------------------------
    cookie_value = cookies or _env("MUSICDWN_COOKIES") or general.get("cookies")
    if cookie_value:
        cfg.cookies = _resolve(base_dir, cookie_value)
        if not cfg.cookies.exists():
            raise ConfigError(f"cookies file not found: {cfg.cookies}")

    # --- embedding mode ------------------------------------------------
    mode = embed_mode or _env("MUSICDWN_EMBED_MODE") or general.get("embed_mode")
    if mode:
        mode = str(mode).lower()
        if mode not in VALID_EMBED_MODES:
            raise ConfigError(
                f"invalid embed mode {mode!r}; expected one of {VALID_EMBED_MODES}")
        cfg.embed_mode = mode

    # --- provider order -------------------------------------------------
    order: Optional[list[str]] = None
    if providers:
        order = list(providers)
    else:
        env_order = _env("MUSICDWN_PROVIDERS")
        if env_order:
            order = [p.strip() for p in env_order.split(",") if p.strip()]
        elif provider_section.get("order"):
            order = [str(p) for p in provider_section["order"]]
    if order:
        cfg.provider_order = order

    # --- logging ----------------------------------------------------------
    level = log_level or _env("MUSICDWN_LOG_LEVEL") or general.get("log_level")
    if level:
        level = str(level).upper()
        if level not in VALID_LOG_LEVELS:
            raise ConfigError(
                f"invalid log level {level!r}; expected one of {VALID_LOG_LEVELS}")
        cfg.log_level = level

    # --- duration tolerance ------------------------------------------------
    if duration_tolerance is not None:
        cfg.duration_tolerance = float(duration_tolerance)
    else:
        tol = _env("MUSICDWN_DURATION_TOLERANCE") or general.get("duration_tolerance")
        if tol is not None:
            try:
                cfg.duration_tolerance = float(tol)
            except (TypeError, ValueError) as exc:
                raise ConfigError(f"invalid duration_tolerance: {tol!r}") from exc

    # --- media server credentials ----------------------------------------
    cfg.subsonic = _server_from_section(
        file_data.get("subsonic", {}) or {}, "SUBSONIC")
    cfg.jellyfin = _server_from_section(
        file_data.get("jellyfin", {}) or {}, "JELLYFIN")
    cfg.plex = _server_from_section(file_data.get("plex", {}) or {}, "PLEX")

    return cfg


def provider_settings(cfg: Config) -> dict[str, dict[str, Any]]:
    """Map provider names to their settings for :func:`build_providers`."""
    return {
        "subsonic": cfg.subsonic.as_dict(),
        "jellyfin": cfg.jellyfin.as_dict(),
        "plex": cfg.plex.as_dict(),
    }
