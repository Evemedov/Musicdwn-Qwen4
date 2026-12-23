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


class TestFeatureConnectorEdges:
    """Bug 1 regression tests: lone names and connector handling."""

    def test_lone_x_feature_kept(self):
        n = normalize_track("Song (feat. X)", "Main Artist")
        assert n.title == "Song"
        assert n.artist == "Main Artist feat. X"

    def test_x_connector_between_names_splits(self):
        n = normalize_track("Song (feat. A x B)", "Main Artist")
        assert n.title == "Song"
        assert n.artist == "Main Artist feat. A, B"

    def test_lone_x_before_ampersand_kept(self):
        n = normalize_track("Song (feat. X & Y)", "Main Artist")
        assert n.title == "Song"
        assert n.artist == "Main Artist feat. X, Y"

    def test_lone_and_feature_kept(self):
        n = normalize_track("Song (feat. And)", "Main Artist")
        assert n.title == "Song"
        assert n.artist == "Main Artist feat. And"

    def test_lone_vs_feature_kept(self):
        n = normalize_track("Song (feat. Vs)", "Main Artist")
        assert n.title == "Song"
        assert n.artist == "Main Artist feat. Vs"

    def test_vs_connector_between_names_splits(self):
        n = normalize_track("Song (feat. A vs. B)", "Main Artist")
        assert n.title == "Song"
        assert n.artist == "Main Artist feat. A, B"

    def test_leading_with_in_band_name_not_canonicalized(self):
        n = normalize_track("Song", "With Confidence")
        assert n.title == "Song"
        assert n.artist == "With Confidence"

    def test_ft_separator_canonicalized(self):
        n = normalize_track("Song", "A ft. B")
        assert n.title == "Song"
        assert n.artist == "A feat. B"

    def test_artist_name_ending_in_ft_unchanged(self):
        # "Swift" contains "ft" but must not be canonicalized.
        n = normalize_track("Song", "Swift")
        assert n.title == "Song"
        assert n.artist == "Swift"

    def test_artist_name_aft_unchanged(self):
        # "Aft" looks like "A" + "ft" but is a single name.
        n = normalize_track("Song", "Aft")
        assert n.title == "Song"
        assert n.artist == "Aft"

    def test_featuring_separator_canonicalized(self):
        n = normalize_track("Song", "A featuring B")
        assert n.artist == "A feat. B"

    def test_no_empty_feature_names_from_edge_connectors(self):
        # Trailing/leading connectors must not yield empty names.
        n = normalize_track("Song (feat. A,)", "Main Artist")
        assert n.artist == "Main Artist feat. A"
        n2 = normalize_track("Song (feat. , B)", "Main Artist")
        assert n2.artist == "Main Artist feat. B"


class TestEmptyArtistFeature:
    """Bug 2 regression tests: features with an empty artist field."""

    def test_empty_artist_single_feature_no_leading_feat(self):
        n = normalize_track("Song (feat. Someone)", "")
        assert n.title == "Song"
        assert n.artist == "Someone"

    def test_empty_artist_multiple_features_joined_without_feat(self):
        n = normalize_track("Song (feat. B & C)", "")
        assert n.title == "Song"
        assert n.artist == "B, C"

    def test_non_empty_artist_still_gets_feat_prefix(self):
        n = normalize_track("Song (feat. Somebody)", "Main Artist")
        assert n.title == "Song"
        assert n.artist == "Main Artist feat. Somebody"
