"""Configuration: CLI flags > environment variables > TOML file > defaults.

The TOML file (path via ``--config``) covers output path/filename template,
format selection, cookies.txt, embedding mode, provider order and logging
level.  No secrets are hardcoded.
"""

from __future__ import annotations

import logging
import math
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .providers import DEFAULT_ORDER, REGISTRY

log = logging.getLogger(__name__)

#: Default output directory: ``musics/`` next to the package (repo root).
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parents[1] / "musics"

#: Default yt-dlp output template (artist subfolder, per spec).
DEFAULT_OUTTMPL = "%(artist,uploader|NA)s/%(title)s.%(ext)s"

VALID_FORMATS = ("opus", "m4a", "mp3")
VALID_EMBED_MODES = ("metadata", "sidecar")
VALID_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


class ConfigError(ValueError):
    """Raised for invalid configuration values."""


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


def _require_str(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{label} must be a string, got {type(value).__name__}")
    return value


def _parse_tolerance(value: Any) -> float:
    if isinstance(value, bool):
        raise ConfigError("duration_tolerance must be a finite non-negative number")
    try:
        tolerance = float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"invalid duration_tolerance: {value!r}") from exc
    if not math.isfinite(tolerance) or tolerance < 0:
        raise ConfigError(
            f"duration_tolerance must be a finite non-negative number: {value!r}")
    return tolerance


def load_toml(path: Path) -> dict[str, Any]:
    """Parse a TOML config file; all read/parse failures become ConfigError."""
    try:
        if not path.exists():
            raise ConfigError(f"config file not found: {path}")
        if not path.is_file():
            raise ConfigError(f"config path is not a regular file: {path}")
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except ConfigError:
        raise
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {path}: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"cannot read config file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"config root must be a table in {path}")
    return data


def _validate_file_data(file_data: dict[str, Any]) -> None:
    """Strictly validate TOML structure/types before using any value."""
    general = file_data.get("general", {})
    if general is None:
        general = {}
    if not isinstance(general, dict):
        raise ConfigError("[general] must be a table")
    for key in ("output_dir", "outtmpl", "cookies", "format", "embed_mode",
                "log_level"):
        if key in general and general[key] is not None:
            if not isinstance(general[key], str):
                raise ConfigError(
                    f"general.{key} must be a string, "
                    f"got {type(general[key]).__name__}")
    if "duration_tolerance" in general and general["duration_tolerance"] is not None:
        value = general["duration_tolerance"]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(
                "general.duration_tolerance must be a number, "
                f"got {type(value).__name__}")

    provider_section = file_data.get("providers", {})
    if provider_section is None:
        provider_section = {}
    if not isinstance(provider_section, dict):
        raise ConfigError("[providers] must be a table")
    if "order" in provider_section and provider_section["order"] is not None:
        order = provider_section["order"]
        if not isinstance(order, list):
            raise ConfigError(
                "providers.order must be a list of provider names")
        for entry in order:
            if not isinstance(entry, str):
                raise ConfigError(
                    "providers.order entries must be strings, "
                    f"got {type(entry).__name__}")


def _normalize_providers(order: list[str], source: str) -> list[str]:
    """Validate, strip and deduplicate provider names, preserving order."""
    result: list[str] = []
    seen: set[str] = set()
    for raw in order:
        if not isinstance(raw, str) or not raw.strip():
            raise ConfigError(f"invalid provider name {raw!r} in {source}")
        name = raw.strip()
        if name not in REGISTRY:
            known = ", ".join(REGISTRY)
            raise ConfigError(
                f"unknown lyrics provider {name!r} in {source}; "
                f"expected one of: {known}")
        if name not in seen:
            seen.add(name)
            result.append(name)
    if not result:
        raise ConfigError(f"no lyrics providers configured in {source}")
    return result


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
    _validate_file_data(file_data)

    general = file_data.get("general") or {}
    provider_section = file_data.get("providers") or {}

    cfg = Config()

    # --- output dir / template ---------------------------------------
    output_value = output or _env("MUSICDWN_OUTPUT_DIR") or general.get("output_dir")
    if output_value:
        cfg.output_dir = _resolve(base_dir, _require_str(
            output_value, "output directory"))
    tmpl_value = outtmpl or _env("MUSICDWN_OUTTMPL") or general.get("outtmpl")
    if tmpl_value:
        cfg.outtmpl = _require_str(tmpl_value, "outtmpl")

    # --- format -------------------------------------------------------
    fmt = audio_format or _env("MUSICDWN_FORMAT") or general.get("format")
    if fmt:
        fmt = _require_str(fmt, "format").lower()
        if fmt not in VALID_FORMATS:
            raise ConfigError(
                f"invalid format {fmt!r}; expected one of {VALID_FORMATS}")
        cfg.audio_format = fmt

    # --- cookies ------------------------------------------------------
    cookie_value = cookies or _env("MUSICDWN_COOKIES") or general.get("cookies")
    if cookie_value:
        cookie_value = _require_str(cookie_value, "cookies")
        cfg.cookies = _resolve(base_dir, cookie_value)
        if not cfg.cookies.is_file():
            raise ConfigError(f"cookies file not found: {cfg.cookies}")

    # --- embedding mode ------------------------------------------------
    mode = embed_mode or _env("MUSICDWN_EMBED_MODE") or general.get("embed_mode")
    if mode:
        mode = _require_str(mode, "embed_mode").lower()
        if mode not in VALID_EMBED_MODES:
            raise ConfigError(
                f"invalid embed mode {mode!r}; expected one of {VALID_EMBED_MODES}")
        cfg.embed_mode = mode

    # --- provider order -------------------------------------------------
    order: Optional[list[str]] = None
    order_source = "configuration"
    if providers:
        order = list(providers)
        order_source = "--provider"
    else:
        env_order = _env("MUSICDWN_PROVIDERS")
        if env_order:
            order = [p.strip() for p in env_order.split(",") if p.strip()]
            order_source = "MUSICDWN_PROVIDERS"
        elif provider_section.get("order") is not None:
            order = list(provider_section["order"])
            order_source = "config providers.order"
    if order is not None:
        cfg.provider_order = _normalize_providers(order, order_source)

    # --- logging ----------------------------------------------------------
    level = log_level or _env("MUSICDWN_LOG_LEVEL") or general.get("log_level")
    if level:
        level = _require_str(level, "log_level").upper()
        if level not in VALID_LOG_LEVELS:
            raise ConfigError(
                f"invalid log level {level!r}; expected one of {VALID_LOG_LEVELS}")
        cfg.log_level = level

    # --- duration tolerance ------------------------------------------------
    if duration_tolerance is not None:
        cfg.duration_tolerance = _parse_tolerance(duration_tolerance)
    else:
        tol = _env("MUSICDWN_DURATION_TOLERANCE")
        if tol is None:
            tol = general.get("duration_tolerance")
        if tol is not None:
            cfg.duration_tolerance = _parse_tolerance(tol)

    return cfg
