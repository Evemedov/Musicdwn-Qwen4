"""Additional parser/rendering edge-case tests."""

import json

from musicdwn.providers.models import LyricsType, format_timestamp
from musicdwn.providers.parsing import (
    classify_text,
    has_lrc_timestamps,
    lyrics_from_text,
    parse_lrc,
    parse_tlayered,
    parse_ttml,
    parse_ttml_time,
)


class TestTimestamps:
    def test_rounding_carry_at_59_999(self):
        assert format_timestamp(59.999) == "[01:00.00]"
        assert format_timestamp(59.999, inline=True) == "<01:00.00>"
        assert format_timestamp(3599.999) == "[60:00.00]"

    def test_negative_and_none_clamped(self):
        assert format_timestamp(-5) == "[00:00.00]"
        assert format_timestamp(None) == "[00:00.00]"

    def test_one_digit_seconds_parsed(self):
        assert has_lrc_timestamps("[0:12.00]One digit")
        lines = parse_lrc("[0:12.00]One digit\n[1:05.50]Next")
        assert [(line.start, line.text) for line in lines] == [
            (12.0, "One digit"), (65.5, "Next")]


class TestEnhancedLrc:
    def test_enhanced_lrc_detected_as_word(self):
        from musicdwn.providers.parsing import lyrics_from_lrc

        text = "[00:01.00]<00:01.00>Hello <00:01.50>world"
        assert classify_text(text) == LyricsType.WORD
        for lyrics in (lyrics_from_text(text, "test"),
                       lyrics_from_lrc(text, "test")):
            assert lyrics is not None
            assert lyrics.type == LyricsType.WORD
            line = lyrics.lines[0]
            assert [w.text for w in line.words] == ["Hello", "world"]
            assert [w.start for w in line.words] == [1.0, 1.5]
            assert line.text == "Hello world"

    def test_timestamped_text_never_single_synced_line(self):
        text = "[00:12.00]First\n[00:20.00]Second"
        lyrics = lyrics_from_text(text, "test")
        assert lyrics is not None
        assert lyrics.type == LyricsType.SYNCED
        assert len(lyrics.lines) == 2
        assert lyrics.to_lrc() == text


class TestTtmlEdges:
    def test_untimed_styling_spans_stay_synced(self):
        xml = (
            '<tt xmlns="http://www.w3.org/ns/ttml"><body><div>'
            '<p begin="1" end="3">'
            '<span>Just</span> <span>styled</span>'
            '</p></div></body></tt>'
        )
        lyrics = parse_ttml(xml, provider="lrcred")
        assert lyrics is not None
        assert lyrics.type == LyricsType.SYNCED
        assert lyrics.lines[0].text == "Just styled"
        assert lyrics.lines[0].words is None

    def test_malformed_times_rejected(self):
        assert parse_ttml_time("-1.0") is None
        assert parse_ttml_time("-00:01") is None
        assert parse_ttml_time("1:2:3:4") is None
        assert parse_ttml_time("01:60") is None
        assert parse_ttml_time("00:00:60") is None
        assert parse_ttml_time("00:00:59.5") == 59.5
        assert parse_ttml_time("01:02:03.5") == 3723.5


class TestTlayeredWhitespace:
    def test_cjk_and_split_fragments_are_glued(self):
        payload = json.dumps([
            {"txt": "你", "ss": {"start": 1000, "dur": 200}},
            {"txt": "好", "ss": {"start": 1200, "dur": 200}},
            {"txt": "世", "ss": {"start": 1400, "dur": 200}},
            {"txt": "界\n", "ss": {"start": 1600, "dur": 200}},
            {"txt": "Hello ", "ss": {"start": 2000, "dur": 300}},
            {"txt": "world\n", "ss": {"start": 2300, "dur": 300}},
            {"txt": "che", "ss": {"start": 3000, "dur": 100}},
            {"txt": "mi", "ss": {"start": 3100, "dur": 100}},
            {"txt": "cals", "ss": {"start": 3200, "dur": 100}},
        ])
        lyrics = parse_tlayered(payload)
        assert lyrics is not None
        assert lyrics.type == LyricsType.WORD
        assert [line.text for line in lyrics.lines] == [
            "你好世界", "Hello world", "chemicals"]
        assert [w.no_space_before for w in lyrics.lines[0].words] == [
            False, True, True, True]
        assert [w.no_space_before for w in lyrics.lines[1].words] == [
            False, False]
        assert [w.no_space_before for w in lyrics.lines[2].words] == [
            False, True, True]


class TestLrcOverflowSeconds:
    """Bug 3: LRC timestamps with seconds >= 60 (e.g. [00:60.50]) used to
    be rejected by _PARTIAL_SECONDS and silently dropped."""

    def test_parse_lrc_accepts_overflow_seconds(self):
        lines = parse_lrc("[00:60.50]line")
        assert len(lines) == 1
        assert lines[0].start == 60.5
        assert lines[0].text == "line"

    def test_has_lrc_timestamps_and_classify(self):
        assert has_lrc_timestamps("[00:60.50]line") is True
        assert classify_text("[00:60.50]line") == LyricsType.SYNCED

    def test_lyrics_from_lrc_normalizes_overflow(self):
        from musicdwn.providers.parsing import lyrics_from_lrc

        lyrics = lyrics_from_lrc("[00:60.50]line", "test")
        assert lyrics is not None
        assert lyrics.type == LyricsType.SYNCED
        assert lyrics.to_lrc() == "[01:00.50]line"

    def test_enhanced_word_stamp_accepts_overflow(self):
        text = "[00:01.00]<00:60.50>word"
        lyrics = lyrics_from_text(text, "test")
        assert lyrics is not None
        assert lyrics.type == LyricsType.WORD
        line = lyrics.lines[0]
        assert [w.text for w in line.words] == ["word"]
        assert line.words[0].start == 60.5


class TestLrcMultiTimestampLines:
    """Bug 4: multi-timestamp LRC lines like [00:01.00][00:30.00]chorus
    used to keep only the last timestamp's line."""

    def test_two_leading_timestamps_share_body(self):
        lines = parse_lrc("[00:01.00][00:30.00]chorus")
        assert [(line.start, line.text) for line in lines] == [
            (1.0, "chorus"), (30.0, "chorus")]

    def test_three_leading_timestamps_share_body(self):
        lines = parse_lrc("[00:01.00][00:30.00][01:00.00]chorus")
        assert [(line.start, line.text) for line in lines] == [
            (1.0, "chorus"), (30.0, "chorus"), (60.0, "chorus")]

    def test_multi_timestamp_line_keeps_order_among_lines(self):
        lines = parse_lrc("[00:01.00][00:30.00]chorus\n[00:45.00]verse")
        assert [(line.start, line.text) for line in lines] == [
            (1.0, "chorus"), (30.0, "chorus"), (45.0, "verse")]
