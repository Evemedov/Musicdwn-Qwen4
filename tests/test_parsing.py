"""Unit tests for lyrics format parsing (LRC, TTML, tlayered) and rendering."""

import textwrap

from musicdwn.providers.models import (
    Lyrics,
    LyricsLine,
    LyricsType,
    LyricsWord,
    join_words,
)
from musicdwn.providers.parsing import (
    classify_text,
    has_lrc_timestamps,
    insert_instrumental_gaps,
    lyrics_from_lrc,
    lyrics_from_text,
    parse_enhanced_lrc,
    parse_lrc,
    parse_lyricsfile,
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

# Unison (Better Lyrics) dialect per PROGRESS.md §2: W3C default TTML
# namespace, itunes:timing="Word", composer:/itunes: attributes, word-level
# <span begin=... end=...> inside <p> lines with clock-format timestamps.
UNISON_TTML_SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<tt xmlns="http://www.w3.org/ns/ttml"
    xmlns:itunes="http://music.apple.com/lyric-ttml-internal"
    xmlns:composer="https://music.apple.com/composer"
    itunes:timing="Word"
    itunes:provider="Unison">
  <body>
    <div>
      <p begin="00:00:08.120" end="00:00:13.400">
        <span begin="00:00:08.120" end="00:00:08.640" composer:role="lead">Open</span>
        <span begin="00:00:08.640" end="00:00:08.920">up</span>
        <span begin="00:00:08.920" end="00:00:09.200">your</span>
        <span begin="00:00:09.200" end="00:00:09.860">eyes</span>
      </p>
      <p begin="00:00:13.400" end="00:00:18.900">
        <span begin="00:00:13.400" end="00:00:13.700">And</span>
        <span begin="00:00:13.700" end="00:00:14.100">we'll</span>
        <span begin="00:00:14.100" end="00:00:14.400">be</span>
        <span begin="00:00:14.400" end="00:00:15.100">free</span>
      </p>
    </div>
  </body>
</tt>"""

# Unison plain-LRC payload (format="lrc" sheets).
UNISON_LRC_SAMPLE = "[00:10.00]Line one\n[00:20.50]Line two"

# Unison line-only TTML (itunes:timing="Line", no word spans).
UNISON_TTML_LINE_SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<tt xmlns="http://www.w3.org/ns/ttml"
    xmlns:itunes="http://music.apple.com/lyric-ttml-internal"
    itunes:timing="Line">
  <body>
    <div>
      <p begin="00:00:02.000" end="00:00:05.000">Just a line</p>
      <p begin="00:00:05.000" end="00:00:09.000">Another line</p>
    </div>
  </body>
</tt>"""

# Lyricsfile (v1.0) word-synced sample modelled on a real lrclib record.
LYRICSFILE_WORD_SAMPLE = """\
version: '1.0'
metadata:
  title: I'll Always Kill Myself Too Late
  artist: Reclaimant of Life
  album: Reclaimant of Life
  duration_ms: 230000
  language: en
  instrumental: false
lines:
- text: Starting my car in the cold, stormy winter
  start_ms: 25640
  end_ms: 28380
  words:
  - text: 'Starting '
    start_ms: 25640
    end_ms: 26220
  - text: 'my '
    start_ms: 26220
    end_ms: 26420
  - text: winter
    start_ms: 28020
- text: Just got an e-mail, they just raised my rent again
  start_ms: 50970
  end_ms: 53930
  words:
  - text: 'Just '
    start_ms: 50970
  - text: 'got '
    start_ms: 51190
  - text: 'an '
    start_ms: 51570
  - text: e-
    start_ms: 51830
  - text: 'mail, '
    start_ms: 51970
  - text: again
    start_ms: 53290
plain: |-
  Starting my car in the cold, stormy winter
"""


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


class TestUnisonFixtures:
    """Unison TTML/LRC dialect fixtures (PROGRESS.md §2 probe facts)."""

    def test_unison_ttml_word_synced(self):
        lyrics = parse_ttml(UNISON_TTML_SAMPLE, provider="unison")
        assert lyrics is not None
        assert lyrics.type == LyricsType.WORD
        assert lyrics.provider == "unison"
        assert len(lyrics.lines) == 2

        first = lyrics.lines[0]
        assert first.start == 8.12
        assert first.end == 13.4
        assert first.text == "Open up your eyes"
        assert first.words is not None
        assert [w.text for w in first.words] == \
            ["Open", "up", "your", "eyes"]
        assert [(w.start, w.end) for w in first.words] == [
            (8.12, 8.64), (8.64, 8.92), (8.92, 9.2), (9.2, 9.86),
        ]

        second = lyrics.lines[1]
        assert second.start == 13.4
        assert second.end == 18.9
        assert second.text == "And we'll be free"
        assert second.words is not None
        assert [w.text for w in second.words] == \
            ["And", "we'll", "be", "free"]
        assert second.words[0].start == 13.4
        assert second.words[-1].end == 15.1

    def test_unison_lrc_payload_is_synced(self):
        lyrics = lyrics_from_text(UNISON_LRC_SAMPLE, "unison")
        assert lyrics is not None
        assert lyrics.type == LyricsType.SYNCED
        assert lyrics.provider == "unison"
        assert len(lyrics.lines) == 2
        assert lyrics.lines[0].start == 10.0
        assert lyrics.lines[0].text == "Line one"
        assert lyrics.lines[1].start == 20.5
        assert lyrics.lines[1].text == "Line two"

    def test_unison_line_only_ttml_is_synced(self):
        lyrics = parse_ttml(UNISON_TTML_LINE_SAMPLE, provider="unison")
        assert lyrics is not None
        assert lyrics.type == LyricsType.SYNCED
        assert [line.text for line in lyrics.lines] == \
            ["Just a line", "Another line"]
        assert all(not line.words for line in lyrics.lines)

    def test_unison_word_ttml_roundtrips_through_enhanced_lrc(self):
        # What actually gets embedded: enhanced LRC must keep the words.
        lyrics = parse_ttml(UNISON_TTML_SAMPLE, provider="unison")
        assert lyrics is not None
        rendered = lyrics.to_lrc()
        assert "[00:08.12]" in rendered
        assert "<00:08.12>Open" in rendered
        again = lyrics_from_text(rendered, "unison")
        assert again is not None
        assert again.type == LyricsType.WORD
        assert [line.text for line in again.lines] == \
            [line.text for line in lyrics.lines]


class TestLyricsfile:
    def test_word_synced(self):
        lyrics = parse_lyricsfile(LYRICSFILE_WORD_SAMPLE)
        assert lyrics is not None
        assert lyrics.type == LyricsType.WORD
        assert lyrics.provider == "lrclib"
        # The 22.59 s silence (end_ms 28380 → start_ms 50970) becomes an
        # explicit instrumental-gap line between the two sung lines.
        assert len(lyrics.lines) == 3
        assert lyrics.lines[1].text == ""
        assert lyrics.lines[1].words is None

    def test_line_timings(self):
        lyrics = parse_lyricsfile(LYRICSFILE_WORD_SAMPLE)
        assert lyrics is not None
        assert lyrics.lines[0].start == 25.64
        assert lyrics.lines[0].end == 28.38
        # Gap marker spans the silence.
        assert lyrics.lines[1].start == 28.38
        assert lyrics.lines[1].end == 50.97
        assert lyrics.lines[2].start == 50.97
        assert lyrics.lines[2].end == 53.93

    def test_word_text_and_timings(self):
        lyrics = parse_lyricsfile(LYRICSFILE_WORD_SAMPLE)
        assert lyrics is not None
        first = lyrics.lines[0]
        assert first.words is not None
        assert [w.text for w in first.words] == ["Starting", "my", "winter"]
        assert [(w.start, w.end) for w in first.words] == [
            (25.64, 26.22), (26.22, 26.42), (28.02, None),
        ]
        assert first.words[-1].end is None

        second = lyrics.lines[2]
        assert second.words is not None
        assert [w.text for w in second.words] == [
            "Just", "got", "an", "e-", "mail,", "again",
        ]
        assert [(w.start, w.end) for w in second.words] == [
            (50.97, None), (51.19, None), (51.57, None),
            (51.83, None), (51.97, None), (53.29, None),
        ]

    def test_no_space_before_glued_fragment(self):
        lyrics = parse_lyricsfile(LYRICSFILE_WORD_SAMPLE)
        assert lyrics is not None
        second = lyrics.lines[2]
        assert second.words is not None
        by_text = {w.text: w for w in second.words}
        assert by_text["mail,"].no_space_before is True
        assert by_text["Just"].no_space_before is False
        assert by_text["got"].no_space_before is False
        assert by_text["an"].no_space_before is False
        assert by_text["e-"].no_space_before is False
        assert by_text["again"].no_space_before is False
        first = lyrics.lines[0]
        assert first.words is not None
        assert [w.no_space_before for w in first.words] == [False, False, False]

    def test_line_text_is_join_of_words(self):
        lyrics = parse_lyricsfile(LYRICSFILE_WORD_SAMPLE)
        assert lyrics is not None
        content = [line for line in lyrics.lines if line.words]
        assert len(content) == 2
        for line in content:
            assert line.text == join_words(line.words)
        assert lyrics.lines[0].text == \
            "Starting my winter"
        assert lyrics.lines[2].text == \
            "Just got an e-mail, again"

    def test_to_lrc_inline_stamps_and_roundtrip(self):
        lyrics = parse_lyricsfile(LYRICSFILE_WORD_SAMPLE)
        assert lyrics is not None
        rendered = lyrics.to_lrc()
        assert "[00:25.64]" in rendered
        assert "<00:25.64>Starting" in rendered
        assert "<00:51.83>e-" in rendered
        assert "<00:51.97>mail," in rendered
        # The gap line renders as a bare timestamp, never with inline stamps.
        assert "[00:28.38]\n" in rendered
        again = lyrics_from_text(rendered, "lrclib")
        assert again is not None
        assert again.type == LyricsType.WORD
        assert again.provider == "lrclib"
        assert [line.text for line in again.lines] == \
            [line.text for line in lyrics.lines]

    def test_line_only_is_synced(self):
        lyrics = parse_lyricsfile(textwrap.dedent("""\
            version: '1.0'
            metadata:
              instrumental: false
            lines:
            - text: Just a line
              start_ms: 1000
              end_ms: 4000
            - text: Another line
              start_ms: 4000
              end_ms: 8000
            """))
        assert lyrics is not None
        assert lyrics.type == LyricsType.SYNCED
        assert lyrics.lines[0].start == 1.0
        assert lyrics.lines[0].end == 4.0
        assert lyrics.lines[0].text == "Just a line"
        assert lyrics.lines[1].start == 4.0
        assert lyrics.lines[1].end == 8.0
        assert all(not line.words for line in lyrics.lines)

    def test_plain_only_is_plain(self):
        lyrics = parse_lyricsfile(textwrap.dedent("""\
            version: '1.0'
            metadata:
              instrumental: false
            plain: |-
              Just a plain line
            """))
        assert lyrics is not None
        assert lyrics.type == LyricsType.PLAIN
        assert lyrics.provider == "lrclib"
        assert [line.text for line in lyrics.lines] == ["Just a plain line"]

    def test_instrumental_is_none(self):
        sample = LYRICSFILE_WORD_SAMPLE.replace(
            "instrumental: false", "instrumental: true")
        assert parse_lyricsfile(sample) is None

    def test_invalid_yaml_is_none(self):
        assert parse_lyricsfile("version: [unclosed") is None

    def test_non_mapping_is_none(self):
        assert parse_lyricsfile("- just\n- a\n- list") is None
        assert parse_lyricsfile("just a string") is None

    def test_unknown_or_missing_version_is_none(self):
        sample = LYRICSFILE_WORD_SAMPLE.replace(
            "version: '1.0'", "version: '2.0'")
        assert parse_lyricsfile(sample) is None
        assert parse_lyricsfile(textwrap.dedent("""\
            metadata:
              instrumental: false
            plain: |-
              Just a plain line
            """)) is None

    def test_missing_lines_and_plain_is_none(self):
        assert parse_lyricsfile(textwrap.dedent("""\
            version: '1.0'
            metadata:
              instrumental: false
            """)) is None

    def test_empty_is_none(self):
        assert parse_lyricsfile("") is None
        assert parse_lyricsfile("   \n") is None


TTML_GAP_SAMPLE = """<?xml version="1.0" encoding="utf-8"?>
<tt xmlns="http://www.w3.org/ns/ttml"
    xmlns:tts="http://www.w3.org/ns/ttml#styling"
    xmlns:itunes="http://musicitunes.com/2009/09/ttmlProfile"
    tts:extendSigs="all" itunes:timing="Line">
  <body>
    <div begin="150.930" end="152.486">
      <p begin="150.930" end="152.486">
        <span begin="150.930" end="152.486">Freeze</span>
      </p>
    </div>
    <div begin="168.076" end="200.000">
      <p begin="168.076" end="172.000">
        <span begin="168.076" end="169.500">Don't</span>
        <span begin="169.500" end="172.000">curse</span>
      </p>
    </div>
  </body>
</tt>"""


class TestInstrumentalGaps:
    """Instrumental-gap markers: empty timestamped lines (PROGRESS.md plan).

    A gap between two sung lines becomes an empty ``LyricsLine`` when the
    previous line's end is known and the silence is ≥ 5.0 s.  Gap lines are
    rendered as a bare ``[mm:ss.xx]``; ``Lyrics.text`` keeps filtering them.
    """

    # --- helper semantics -------------------------------------------------

    def test_boundary_exactly_five_seconds_inserts(self):
        out = insert_instrumental_gaps([
            LyricsLine(0.0, end=10.0, text="a"),
            LyricsLine(15.0, text="b"),
        ])
        assert len(out) == 3
        gap = out[1]
        assert gap.text == ""
        assert gap.start == 10.0
        assert gap.end == 15.0

    def test_boundary_just_under_five_seconds_does_not_insert(self):
        out = insert_instrumental_gaps([
            LyricsLine(0.0, end=10.0, text="a"),
            LyricsLine(14.99, text="b"),
        ])
        assert len(out) == 2
        assert all(line.text for line in out)

    def test_unknown_previous_end_prevents_insertion(self):
        out = insert_instrumental_gaps([
            LyricsLine(0.0, end=None, text="a"),
            LyricsLine(30.0, text="b"),
        ])
        assert len(out) == 2

    def test_leading_and_trailing_empties_removed(self):
        out = insert_instrumental_gaps([
            LyricsLine(5.0, text=""),
            LyricsLine(8.0, text="a"),
            LyricsLine(20.0, text="b"),
            LyricsLine(30.0, text=""),
        ])
        assert [line.text for line in out] == ["a", "b"]

    def test_consecutive_empties_collapsed(self):
        out = insert_instrumental_gaps([
            LyricsLine(8.0, text="a"),
            LyricsLine(10.0, text=""),
            LyricsLine(11.0, text=""),
            LyricsLine(12.0, text=""),
            LyricsLine(20.0, text="b"),
        ])
        assert [line.text for line in out] == ["a", "", "b"]
        # The kept marker keeps its own timestamp, no synthesized duplicate.
        assert out[1].start == 10.0

    def test_explicit_marker_in_gap_interval_not_duplicated(self):
        # A source-supplied empty line inside what would be the gap interval
        # is kept; no second empty line is synthesized for the same gap.
        out = insert_instrumental_gaps([
            LyricsLine(0.0, end=10.0, text="a"),
            LyricsLine(12.0, text=""),
            LyricsLine(20.0, text="b"),
        ])
        assert [line.text for line in out] == ["a", "", "b"]
        assert out[1].start == 12.0

    # --- parser integration ------------------------------------------------

    def test_standard_lrc_keeps_explicit_blank_lines(self):
        # Standard LRC has no end times, so gaps cannot be synthesized —
        # but explicit blank timed lines from the source are preserved.
        lines = parse_lrc(
            "[00:10.00]First\n[00:12.34] \n[00:20.00]Second")
        assert [(line.start, line.text) for line in lines] == [
            (10.0, "First"), (12.34, ""), (20.0, "Second"),
        ]

    def test_lrc_blank_lines_render_bare_and_filter_from_text(self):
        lyrics = lyrics_from_lrc(
            "[00:10.00]First\n[00:12.34]\n[00:20.00]Second", "test")
        assert lyrics is not None
        rendered = lyrics.to_lrc()
        assert rendered == "[00:10.00]First\n[00:12.34]\n[00:20.00]Second"
        # Plain rendering is unchanged: gap lines are filtered out.
        assert lyrics.text == "First\nSecond"
        assert not lyrics.is_empty()

    def test_lrc_roundtrip_preserves_blank_line(self):
        lyrics = lyrics_from_lrc(
            "[00:10.00]First\n[00:12.34]\n[00:20.00]Second", "test")
        assert lyrics is not None
        again = lyrics_from_lrc(lyrics.to_lrc(), "test")
        assert again is not None
        assert [(line.start, line.text) for line in again.lines] == [
            (10.0, "First"), (12.34, ""), (20.0, "Second"),
        ]

    def test_ttml_inserts_gap_at_five_seconds(self):
        xml = textwrap.dedent("""\
            <?xml version="1.0"?>
            <tt xmlns="http://www.w3.org/ns/ttml"><body><div>
              <p begin="00:00:10.000" end="00:00:12.000">Line one</p>
              <p begin="00:00:17.000" end="00:00:20.000">Line two</p>
            </div></body></tt>""")
        lyrics = parse_ttml(xml, provider="lrcred")
        assert lyrics is not None
        assert len(lyrics.lines) == 3
        gap = lyrics.lines[1]
        assert gap.text == ""
        assert gap.start == 12.0
        assert gap.end == 17.0

    def test_ttml_below_five_seconds_no_gap(self):
        xml = textwrap.dedent("""\
            <?xml version="1.0"?>
            <tt xmlns="http://www.w3.org/ns/ttml"><body><div>
              <p begin="00:00:10.000" end="00:00:12.000">Line one</p>
              <p begin="00:00:16.900" end="00:00:20.000">Line two</p>
            </div></body></tt>""")
        lyrics = parse_ttml(xml, provider="lrcred")
        assert lyrics is not None
        assert len(lyrics.lines) == 2
        assert all(line.text for line in lyrics.lines)

    def test_ttml_gap_across_divs(self):
        # Reported shape: end-of-div 152.486 → begin-of-next-div 168.076.
        lyrics = parse_ttml(TTML_GAP_SAMPLE, provider="lrcred")
        assert lyrics is not None
        assert lyrics.type == LyricsType.WORD
        assert len(lyrics.lines) == 3
        first, gap, second = lyrics.lines
        assert (first.start, first.end) == (150.93, 152.486)
        assert gap.text == ""
        assert (gap.start, gap.end) == (152.486, 168.076)
        assert (second.start, second.end) == (168.076, 172.0)

    def test_ttml_gap_line_has_no_inline_stamps(self):
        lyrics = parse_ttml(TTML_GAP_SAMPLE, provider="lrcred")
        assert lyrics is not None
        rendered = lyrics.to_lrc()
        lines = rendered.splitlines()
        gap_lines = [ln for ln in lines if ln.startswith("[") and "<" not in ln]
        assert len(gap_lines) == 1
        assert gap_lines[0] == "[02:32.49]"

    def test_enhanced_lrc_captures_trailing_end_stamp(self):
        # lrc.red shape: "...Freeze<02:32.49>" — the trailing text-less
        # stamp is the line's end, enabling gap synthesis.
        lyrics = parse_enhanced_lrc(
            "[02:30.93]<02:30.93>Freeze<02:32.49>\n"
            "[02:48.08]<02:48.08>Don't <02:48.40>curse",
            "lrcred")
        assert lyrics is not None
        first = lyrics.lines[0]
        assert first.end == 152.49
        assert first.words[-1].end == 152.49
        # The 15.6 s silence becomes an explicit gap line.
        assert len(lyrics.lines) == 3
        gap = lyrics.lines[1]
        assert gap.text == ""
        assert gap.start == 152.49
        assert gap.end == lyrics.lines[2].start

    def test_enhanced_lrc_gap_roundtrip_stays_word(self):
        lyrics = parse_enhanced_lrc(
            "[02:30.93]<02:30.93>Freeze<02:32.49>\n"
            "[02:48.08]<02:48.08>Don't <02:48.40>curse",
            "lrcred")
        assert lyrics is not None
        rendered = lyrics.to_lrc()
        assert "[02:32.49]\n" in rendered
        again = lyrics_from_text(rendered, "lrcred")
        assert again is not None
        assert again.type == LyricsType.WORD
        assert [line.text for line in again.lines] == \
            [line.text for line in lyrics.lines]
        assert again.lines[1].text == ""

    def test_lyricsfile_end_ms_gap(self):
        sample = textwrap.dedent("""\
            version: '1.0'
            metadata:
              instrumental: false
            lines:
            - text: First line
              start_ms: 1000
              end_ms: 2000
            - text: Second line
              start_ms: 10000
              end_ms: 12000
            """)
        lyrics = parse_lyricsfile(sample)
        assert lyrics is not None
        assert len(lyrics.lines) == 3
        gap = lyrics.lines[1]
        assert gap.text == ""
        assert (gap.start, gap.end) == (2.0, 10.0)

    def test_tlayered_gap_from_entry_durations(self):
        import json as _json
        payload = _json.dumps([
            {"txt": "Hello\n", "ss": {"start": 1000, "dur": 400}},
            {"txt": "World", "ss": {"start": 20000, "dur": 300}},
        ])
        lyrics = parse_tlayered(payload)
        assert lyrics is not None
        assert len(lyrics.lines) == 3
        gap = lyrics.lines[1]
        assert gap.text == ""
        assert gap.start == 1.4
        assert gap.end == 20.0

    def test_gap_only_lyrics_is_empty(self):
        # A document with nothing but empty timed lines yields no lyrics.
        lyrics = lyrics_from_text("[00:10.00]\n[00:20.00]\n", "test")
        assert lyrics is None
