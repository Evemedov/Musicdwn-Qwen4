"""Unit tests for title/artist normalization (standalone function)."""

from musicdwn.normalize import norm_key, normalize_track, token_similarity


class TestDecorations:
    def test_official_video_stripped(self):
        n = normalize_track("Song Title (OFFICIAL VIDEO)", "Artist")
        assert n.title == "Song Title"
        assert n.artist == "Artist"

    def test_official_music_video_stripped(self):
        n = normalize_track("Song (Official Music Video)", "Artist")
        assert n.title == "Song"

    def test_lyrics_and_lyric_video_stripped(self):
        assert normalize_track("Song (Lyrics)", "A").title == "Song"
        assert normalize_track("Song (Lyric Video)", "A").title == "Song"
        assert normalize_track("Song [LYRICS]", "A").title == "Song"

    def test_hq_stripped(self):
        assert normalize_track("Song (HQ)", "A").title == "Song"
        assert normalize_track("Song [HD]", "A").title == "Song"

    def test_remastered_stripped(self):
        assert normalize_track("Song (Remastered 2011)", "A").title == "Song"
        assert normalize_track("Song (Remaster)", "A").title == "Song"

    def test_multiple_decorations_stripped(self):
        n = normalize_track("Song (Official Video) (HQ) [Remastered]", "Artist")
        assert n.title == "Song"

    def test_meaningful_parenthesis_kept(self):
        n = normalize_track("Song (Live at Wembley)", "Artist")
        assert n.title == "Song (Live at Wembley)"

    def test_empty_after_strip_falls_back_to_raw(self):
        n = normalize_track("(OFFICIAL VIDEO)", "Artist")
        assert n.title == "(OFFICIAL VIDEO)"


class TestFeaturedArtists:
    def test_feat_moved_to_artist(self):
        n = normalize_track("Song (feat. Somebody)", "Main Artist")
        assert n.title == "Song"
        assert n.artist == "Main Artist feat. Somebody"

    def test_ft_and_with_separators(self):
        n = normalize_track("Song (ft. B) (with C)", "A")
        assert n.artist == "A feat. B, C"
        n2 = normalize_track("Song (featuring B)", "A")
        assert n2.artist == "A feat. B"

    def test_multiple_features(self):
        n = normalize_track("Song (feat. B & C, D)", "A")
        assert n.artist == "A feat. B, C, D"

    def test_existing_feature_in_artist_not_duplicated(self):
        n = normalize_track("Song (feat. B)", "A feat. B")
        assert n.artist == "A feat. B"

    def test_canon_feature_separators_in_artist(self):
        n = normalize_track("Song", "A ft. B")
        assert n.artist == "A feat. B"


class TestArtistTitleSplit:
    def test_split_when_artist_missing(self):
        n = normalize_track(
            "Electric Callboy - WE GOT THE MOVES (OFFICIAL VIDEO)", "NA")
        assert n.title == "WE GOT THE MOVES"
        assert n.artist == "Electric Callboy"

    def test_split_when_artist_present_and_similar(self):
        n = normalize_track("Electric Callboy - Some Song", "Electric Callboy")
        assert n.title == "Some Song"
        assert n.artist == "Electric Callboy"

    def test_no_split_for_plain_title(self):
        n = normalize_track("Some Song", "Artist")
        assert n.title == "Some Song"
        assert n.artist == "Artist"

    def test_dash_in_title_without_artist_split_keeps_title(self):
        # Left side unrelated to the known artist → title kept intact.
        n = normalize_track("Woke Up - Late Night Drive", "Artist")
        assert n.title == "Woke Up - Late Night Drive"
        assert n.artist == "Artist"


class TestArtistCleanup:
    def test_vevo_suffix_stripped(self):
        n = normalize_track("Song", "Artist VEVO")
        assert n.artist == "Artist"

    def test_vevo_prefix_stripped(self):
        n = normalize_track("Song", "VEVO Artist")
        assert n.artist == "Artist"

    def test_whitespace_collapsed(self):
        n = normalize_track("Song   Title   ( HQ )", "  Artist   VEVO  ")
        assert n.title == "Song Title"
        assert n.artist == "Artist"

    def test_edge_punctuation_stripped(self):
        n = normalize_track("- Song Title -", "Artist,")
        assert n.title == "Song Title"
        assert n.artist == "Artist"


class TestComparisonHelpers:
    def test_norm_key_casefolds(self):
        assert norm_key("OFFICIAL VIDEO") == norm_key("official video")
        assert norm_key("Glimpse Of Us!") == "glimpse of us"

    def test_token_similarity(self):
        assert token_similarity("Glimpse of Us", "glimpse OF us") == 1.0
        assert token_similarity("Song", "Other") == 0.0
        assert token_similarity("a b c", "a b d") == 0.5
        assert token_similarity("", "x") == 0.0

    def test_raw_values_untouched_by_caller_pattern(self):
        # normalize_track returns cleaned values only; raw strings are the
        # caller's responsibility and must never be mutated.
        raw_title = "Song (OFFICIAL VIDEO)"
        raw_artist = "Artist VEVO"
        normalize_track(raw_title, raw_artist)
        assert raw_title == "Song (OFFICIAL VIDEO)"
        assert raw_artist == "Artist VEVO"
