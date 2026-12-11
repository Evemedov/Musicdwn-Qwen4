"""Unit tests for lyrics format parsing (LRC, TTML, tlayered) and rendering."""

import textwrap

from musicdwn.providers.models import Lyrics, LyricsLine, LyricsType, LyricsWord
from musicdwn.providers.parsing import (
    classify_text,
    has_lrc_timestamps,
    lyrics_from_lrc,
    parse_lrc,
    parse_tlayered,
    parse_ttml,
    parse_ttml_time,
)

LRC_SAMPLE = textwrap.dedent("""\
    [ar:Some Artist]
    [ti:Some Song]
    [00:12.00]First line
    [01:02.50]Second line
    [by:someone]
    """)

TTML_WORD_SAMPLE = """<?xml version="1.0"?>
<tt xmlns="http://www.w3.org/ns/ttml" xmlns:lrc="http://lrc.red/lyric-ttml-internal">
  <body dur="3:53.456">
    <div begin="17.193" end="50.025">
      <p begin="17.193" end="20.260" lrc:key="L1">
        <span begin="17.193" end="17.607">She'd</span>
        <span begin="17.607" end="17.940">take</span>
        <span begin="17.940" end="18.113">the</span>
        <span begin="18.113" end="18.666">world</span>
      </p>
      <p begin="21.006" end="23.774" lrc:key="L2">
        <span begin="21.006" end="21.235">If</span>
        <span begin="21.235" end="21.616">it</span>
      </p>
    </div>
  </body>
</tt>"""

TTML_LINE_SAMPLE = """<?xml version="1.0"?>
<tt xmlns="http://www.w3.org/ns/ttml">
  <body>
    <div>
      <p begin="1.000" end="4.000">Just a line</p>
      <p begin="4.000" end="8.000">Another line</p>
    </div>
  </body>
</tt>"""

TLAYERED_SAMPLE = (
    '[{"txt":"Hello ","ss":{"start":1000,"dur":400}},'
    '{"txt":"world\\n","ss":{"start":1400,"dur":500}},'
    '{"txt":"Next line","ss":{"start":2000,"dur":900}}]'
)


class TestLrc:
    def test_has_timestamps(self):
        assert has_lrc_timestamps(LRC_SAMPLE)
        assert not has_lrc_timestamps("plain words only")

    def test_classify_text(self):
        assert classify_text(LRC_SAMPLE) == LyricsType.SYNCED
        assert classify_text("plain") == LyricsType.PLAIN

    def test_parse_lrc_times_and_metadata(self):
        lines = parse_lrc(LRC_SAMPLE)
        assert len(lines) == 2
        assert lines[0].start == 12.0
        assert lines[0].text == "First line"
        assert lines[1].start == 62.5
        assert lines[1].text == "Second line"

    def test_lyrics_from_lrc_type(self):
        lyrics = lyrics_from_lrc(LRC_SAMPLE, "test")
        assert lyrics is not None
        assert lyrics.type == LyricsType.SYNCED
        assert not lyrics.is_empty()

    def test_lyrics_from_lrc_empty(self):
        assert lyrics_from_lrc("no timestamps here", "test") is None

    def test_to_lrc_roundtrip(self):
        lyrics = lyrics_from_lrc(LRC_SAMPLE, "test")
        rendered = lyrics.to_lrc()
        again = lyrics_from_lrc(rendered, "test")
        assert again is not None
        assert [line.text for line in again.lines] == [
            line.text for line in lyrics.lines]
        assert again.lines[1].start == lyrics.lines[1].start


class TestTtml:
    def test_word_synced(self):
        lyrics = parse_ttml(TTML_WORD_SAMPLE, provider="lrcred")
        assert lyrics is not None
        assert lyrics.type == LyricsType.WORD
        first = lyrics.lines[0]
        assert first.start == 17.193
        assert first.words is not None
        assert [w.text for w in first.words] == ["She'd", "take", "the", "world"]
        assert first.words[0].start == 17.193
        assert first.words[0].end == 17.607

    def test_line_only_ttml_is_synced(self):
        lyrics = parse_ttml(TTML_LINE_SAMPLE, provider="lrcred")
        assert lyrics is not None
        assert lyrics.type == LyricsType.SYNCED
        assert lyrics.lines[0].text == "Just a line"

    def test_invalid_xml(self):
        assert parse_ttml("<not><valid") is None

    def test_time_parsing(self):
        assert parse_ttml_time("17.193") == 17.193
        assert parse_ttml_time("00:01:30.500") == 90.5
        assert parse_ttml_time(None) is None
        assert parse_ttml_time("garbage") is None


class TestTlayered:
    def test_word_synced(self):
        lyrics = parse_tlayered(TLAYERED_SAMPLE)
        assert lyrics is not None
        assert lyrics.type == LyricsType.WORD
        assert len(lyrics.lines) == 2  # "\n" in "world\n" closes the first line
        assert lyrics.lines[0].start == 1.0
        assert [w.text for w in lyrics.lines[0].words] == ["Hello", "world"]
        assert lyrics.lines[1].text == "Next line"

    def test_invalid_payload(self):
        assert parse_tlayered("not json") is None
        assert parse_tlayered([]) is None


class TestEnhancedLrcRendering:
    def test_word_synced_renders_nested_timestamps(self):
        lyrics = Lyrics(
            type=LyricsType.WORD,
            provider="test",
            lines=[LyricsLine(
                start=17.193,
                text="She'd take",
                words=[
                    LyricsWord(17.193, 17.607, "She'd"),
                    LyricsWord(17.607, 17.940, "take"),
                ],
            )],
        )
        rendered = lyrics.to_lrc()
        assert rendered == "[00:17.19]<00:17.19>She'd <00:17.61>take"

    def test_plain_rendering_has_no_timestamps(self):
        lyrics = Lyrics(type=LyricsType.PLAIN, provider="t",
                        lines=[LyricsLine(0.0, text="line one\nline two")])
        assert lyrics.to_lrc() == "line one\nline two"
        assert lyrics.to_plain() == "line one\nline two"
