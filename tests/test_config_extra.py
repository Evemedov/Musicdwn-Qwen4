"""Configuration and filesystem error-handling tests."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from musicdwn import __version__
from musicdwn.cli import app
from musicdwn.config import Config, ConfigError, build_config
from musicdwn.downloader import download

ENV_KEYS = (
    "MUSICDWN_OUTPUT_DIR", "MUSICDWN_OUTTMPL", "MUSICDWN_FORMAT",
    "MUSICDWN_COOKIES", "MUSICDWN_EMBED_MODE", "MUSICDWN_PROVIDERS",
    "MUSICDWN_LOG_LEVEL", "MUSICDWN_DURATION_TOLERANCE",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def _write(tmp_path, text: str) -> Path:
    path = tmp_path / "musicdwn.toml"
    path.write_text(text, encoding="utf-8")
    return path


class TestToleranceValidation:
    def test_cli_negative_and_nan_rejected(self):
        for value in (-1.0, float("nan"), float("inf")):
            with pytest.raises(ConfigError):
                build_config(duration_tolerance=value)

    def test_env_nan_rejected(self, monkeypatch):
        monkeypatch.setenv("MUSICDWN_DURATION_TOLERANCE", "nan")
        with pytest.raises(ConfigError):
            build_config()

    def test_file_negative_rejected(self, tmp_path):
        path = _write(tmp_path, "[general]\nduration_tolerance = -5\n")
        with pytest.raises(ConfigError):
            build_config(path)

    def test_zero_tolerance_allowed(self):
        assert build_config(duration_tolerance=0).duration_tolerance == 0.0


class TestTomlValidation:
    @pytest.mark.parametrize("text", [
        'general = "oops"\n',
        'providers = "lrclib"\n',
        '[general]\noutput_dir = 5\n',
        '[general]\nduration_tolerance = "10"\n',
        '[general]\nduration_tolerance = true\n',
        '[providers]\norder = "lrclib"\n',
        '[providers]\norder = [1]\n',
    ])
    def test_malformed_types_raise_config_error(self, tmp_path, text):
        with pytest.raises(ConfigError):
            build_config(_write(tmp_path, text))

    def test_unknown_provider_raises(self, tmp_path):
        with pytest.raises(ConfigError):
            build_config(providers=["subsonic"])
        path = _write(tmp_path, '[providers]\norder = ["typo"]\n')
        with pytest.raises(ConfigError):
            build_config(path)

    def test_duplicate_providers_deduplicated(self, tmp_path):
        path = _write(
            tmp_path,
            '[providers]\norder = ["lrclib", "ytmusic", "lrclib"]\n')
        cfg = build_config(path)
        assert cfg.provider_order == ["lrclib", "ytmusic"]

    def test_missing_and_directory_config_raise_config_error(self, tmp_path):
        with pytest.raises(ConfigError):
            build_config(tmp_path / "missing.toml")
        with pytest.raises(ConfigError):
            build_config(tmp_path)

    def test_unreadable_config_raises_config_error(self, tmp_path, monkeypatch):
        path = _write(tmp_path, "[general]\n")
        original_open = Path.open

        def deny(self, *args, **kwargs):
            if self == path:
                raise PermissionError(13, "denied")
            return original_open(self, *args, **kwargs)

        monkeypatch.setattr(Path, "open", deny)
        with pytest.raises(ConfigError):
            build_config(path)


def test_unwritable_output_dir_returns_error(tmp_path):
    not_a_dir = tmp_path / "blocker"
    not_a_dir.write_text("file", encoding="utf-8")
    cfg = Config(output_dir=not_a_dir)
    results, error = download(cfg, "https://example.com/watch?v=x")
    assert results == []
    assert error is not None and "cannot create output directory" in error


class TestVersionOption:
    def test_version_flag_prints_and_exits(self):
        result = CliRunner().invoke(app, ["--version"])
        assert result.exit_code == 0
        assert __version__ in result.output

    def test_option_value_named_version_does_not_print_version(
            self, monkeypatch):
        captured = {}

        def fake_download(cfg, url, force=False):
            captured["outtmpl"] = cfg.outtmpl
            return [], "stop"

        monkeypatch.setattr("musicdwn.cli.download", fake_download)
        result = CliRunner().invoke(
            app, ["download", "https://example.com", "--outtmpl", "--version"])
        assert result.exit_code == 2
        assert __version__ not in result.output
        assert captured["outtmpl"] == "--version"


class TestUnisonProviderConfig:
    """``unison`` is a valid provider name via REGISTRY (PROGRESS.md T9)."""

    def test_build_config_accepts_unison(self):
        cfg = build_config(providers=["unison"])
        assert cfg.provider_order == ["unison"]

    def test_toml_order_with_unison_dedupes(self, tmp_path):
        path = _write(
            tmp_path,
            '[providers]\norder = ["lrclib", "unison", "lrclib"]\n')
        cfg = build_config(path)
        assert cfg.provider_order == ["lrclib", "unison"]

    def test_env_providers_with_unison(self, monkeypatch):
        monkeypatch.setenv("MUSICDWN_PROVIDERS", "unison,lrclib")
        cfg = build_config()
        assert cfg.provider_order == ["unison", "lrclib"]

    def test_default_order_includes_unison(self):
        # Default config (no file, no env, no CLI) uses DEFAULT_ORDER.
        cfg = build_config()
        assert cfg.provider_order == ["ytmusic", "lrcred", "lrclib",
                                      "unison", "kugou", "netease"]
