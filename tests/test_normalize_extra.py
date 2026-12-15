"""Additional normalization tests: Unicode, hyphens, features, brackets."""

from musicdwn.normalize import norm_key, normalize_track, token_similarity


class TestUnicode:
    def test_norm_key_keeps_unicode_letters(self):
        assert norm_key("Привет, Мир!") == "привет мир"
        assert norm_key("夜に駆ける") == "夜に駆ける"
        assert norm_key("Déjà Vu") == "déjà vu"
        assert norm_key("你好，世界") == "你好 世界"

    def test_similarity_works_for_non_latin(self):
        assert token_similarity("夜に駆ける", "夜に駆ける") == 1.0
        assert token_similarity("Déjà Vu", "déjà vu") == 1.0
        assert token_similarity("Привет", "Другой") == 0.0


class TestHyphenatedArtists:
    def test_split_artist_with_internal_hyphen(self):
        n = normalize_track("Jay-Z - Empire State", "NA")
        assert n.title == "Empire State"
        assert n.artist == "Jay-Z"

    def test_split_multiword_hyphenated_artist(self):
        n = normalize_track("Twenty-One Pilots - Stressed Out", "")
        assert n.title == "Stressed Out"
        assert n.artist == "Twenty-One Pilots"


class TestFeatureDetection:
    def test_with_not_at_start_is_kept_in_title(self):
        n = normalize_track("Song (Dance with Me)", "Artist")
        assert n.title == "Song (Dance with Me)"
        assert n.artist == "Artist"

    def test_instrumentation_with_strings_is_decoration(self):
        n = normalize_track("Song (with strings)", "Artist")
        assert n.title == "Song"
        assert n.artist == "Artist"

    def test_feature_only_when_group_starts_with_keyword(self):
        n = normalize_track("Song (something feat. B)", "A")
        assert n.title == "Song (something feat. B)"
        assert n.artist == "A"

    def test_multiword_feature_not_duplicated(self):
        n = normalize_track("Song (feat. The Weeknd)", "Artist feat. The Weeknd")
        assert n.title == "Song"
        assert n.artist == "Artist feat. The Weeknd"


class TestNestedBrackets:
    def test_nested_meaningful_and_decoration(self):
        n = normalize_track("Song (Live (Remastered))", "Artist")
        assert n.title == "Song (Live)"
        assert n.artist == "Artist"

    def test_nested_fully_decorative_dropped(self):
        n = normalize_track("Song ((Official Video))", "Artist")
        assert n.title == "Song"

    def test_nested_feature_group_consumed(self):
        n = normalize_track("Song (feat. B (Live))", "A")
        assert n.title == "Song"
        assert n.artist.startswith("A feat. B")

    def test_mismatched_brackets_not_paired(self):
        n = normalize_track("Song (Live]", "Artist")
        assert n.title == "Song (Live]"
        assert n.artist == "Artist"
