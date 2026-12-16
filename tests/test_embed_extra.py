"""Additional sidecar embedding tests: errors, atomicity, stale files."""

import pytest

from musicdwn.embed import EmbedError, embed_lyrics, has_lyrics
from musicdwn.providers.models import Lyrics, LyricsLine, LyricsType


def _lyrics(kind: LyricsType) -> Lyrics:
    if kind == LyricsType.PLAIN:
        return Lyrics(type=kind, provider="test",
                      lines=[LyricsLine(0.0, text="plain words")])
    return Lyrics(type=kind, provider="test",
                  lines=[LyricsLine(1.0, text="timed line")])


@pytest.fixture(autouse=True)
def _no_ffprobe(monkeypatch):
    monkeypatch.setattr("musicdwn.embed._ffprobe_check", lambda path: None)


def test_plain_sidecar_marks_file_and_counts(tmp_path):
    audio = tmp_path / "song.opus"
    audio.write_bytes(b"")
    out = embed_lyrics(audio, _lyrics(LyricsType.PLAIN), "sidecar")
    assert out == tmp_path / "song.txt"
    assert out.read_text(encoding="utf-8") == "plain words"
    assert has_lyrics(audio) is True


def test_unrelated_txt_and_lrc_do_not_count(tmp_path):
    audio = tmp_path / "song.opus"
    audio.write_bytes(b"")
    txt = tmp_path / "song.txt"
    txt.write_text("notes about this track", encoding="utf-8")
    assert has_lyrics(audio) is False
    txt.unlink()
    lrc = tmp_path / "song.lrc"
    lrc.write_text("not a timestamped lyric file", encoding="utf-8")
    assert has_lyrics(audio) is False
    lrc.write_text("[00:01.00]real lyric", encoding="utf-8")
    assert has_lyrics(audio) is True


def test_switching_lyric_type_removes_opposite_sidecar(tmp_path):
    audio = tmp_path / "song.opus"
    audio.write_bytes(b"")
    old_txt = tmp_path / "song.txt"
    old_txt.write_text("old", encoding="utf-8")
    out = embed_lyrics(audio, _lyrics(LyricsType.SYNCED), "sidecar")
    assert out == tmp_path / "song.lrc"
    assert out.exists()
    assert not old_txt.exists()

    old_lrc = out
    out2 = embed_lyrics(audio, _lyrics(LyricsType.PLAIN), "sidecar")
    assert out2 == tmp_path / "song.txt"
    assert out2.exists()
    assert not old_lrc.exists()


def test_sidecar_write_oserror_becomes_embed_error(tmp_path, monkeypatch):
    audio = tmp_path / "song.opus"
    audio.write_bytes(b"")

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("musicdwn.embed.tempfile.mkstemp", fail)
    with pytest.raises(EmbedError):
        embed_lyrics(audio, _lyrics(LyricsType.SYNCED), "sidecar")


def test_failed_atomic_replace_preserves_old_sidecar(tmp_path, monkeypatch):
    audio = tmp_path / "song.opus"
    audio.write_bytes(b"")
    lrc = tmp_path / "song.lrc"
    lrc.write_text("[00:01.00]old content", encoding="utf-8")

    monkeypatch.setattr(
        "musicdwn.embed.os.replace",
        lambda *a, **k: (_ for _ in ()).throw(OSError("replace failed")))
    with pytest.raises(EmbedError):
        embed_lyrics(audio, _lyrics(LyricsType.SYNCED), "sidecar")
    assert lrc.read_text(encoding="utf-8") == "[00:01.00]old content"
    leftovers = [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


def test_sidecar_readback_mismatch_is_reported(tmp_path, monkeypatch):
    audio = tmp_path / "song.opus"
    audio.write_bytes(b"")
    lrc = tmp_path / "song.lrc"

    def fake_embed(path, lyrics):
        lrc.write_text("[00:99.00]wrong", encoding="utf-8")
        return lrc

    monkeypatch.setattr("musicdwn.embed._embed_sidecar", fake_embed)
    with pytest.raises(EmbedError):
        embed_lyrics(audio, _lyrics(LyricsType.SYNCED), "sidecar")
