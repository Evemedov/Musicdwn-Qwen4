"""Title/artist normalization for provider searches.

YouTube Music metadata is noisy: titles carry decorations such as
``(OFFICIAL VIDEO)``, ``(Lyrics)`` or ``(Remastered 2011)``, featured artists
are hidden inside title parentheses, whole ``Artist - Title`` pairs are
embedded in the title field, and artist names carry ``VEVO`` suffixes.

:func:`normalize_track` extracts clean values used *only* for provider
searches and matching.  The raw values are kept by the caller for logging and
for output filename templates.

This module is standalone (no network, no I/O) and unit-tested.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Optional

__all__ = ["NormalizedTrack", "normalize_track", "norm_key", "token_similarity"]

# Phrases (matched against a casefolded, punctuation-free group content) that
# mark a parenthetical/bracketed decoration which can be dropped entirely.
_DECOR_PATTERNS = (
    r"official(?:\s+(?:music)?)?\s+video(?:\s+h[qs])?",
    r"music\s+video(?:\s+h[qs])?",
    r"lyric(?:al)?(?:\s+video)?",
    r"lyrics?",
    r"remaster(?:ed)?(?:\s*\d{4})?",
    r"hd|hq",
    r"mv",
    r"visuali[sz]er",
    r"official\s+audio",
    r"audio",
    r"video",
    r"explicit",
    r"clean",
    r"\d{3,4}p",
    r"\d{2,3}\s*fps",
    r"[48]k",
    r"official",
    r"new\s+release",
    r"out\s+now",
    # Instrumentation credits like "(with strings)" are not featured artists.
    r"with\s+(?:strings?|orchestra|choir|piano|guitar|band|ensemble|"
    r"vocals?|synth(?:s|esizer)?|sax(?:ophone)?|drums?|percussion|brass|"
    r"horns?|strings?\s+section)",
)

# "feat. X" / "ft. X" / "featuring X" / "with X" at the *start* of a
# bracketed group.  The optional-dot form is matched explicitly because "\b"
# does not fire between "." and a following space.
_FEAT_RE = re.compile(r"(?i)^\s*(?:feat|featuring|ft|with)\b\.?\s+(.+)$")

# "Artist - Title" / "Artist – Title" / "Artist — Title".  Hyphens inside the
# left-hand side (e.g. "Jay-Z", "Twenty-One Pilots") are allowed; only a dash
# surrounded by whitespace is the separator.
_SPLIT_RE = re.compile(r"^\s*([^|]{1,80}?)\s+[-–—]\s+(.+)$")

_VEVO_RE = re.compile(r"(?i)\bvevo\b")
# Feature separators inside an artist string, but only a whitespace-separated
# keyword that follows an existing (non-empty) name: a leading "With ..." in a
# band name (e.g. "With Confidence") or words merely ending in "ft"/"with"
# (e.g. "Swift", "Aft") must survive untouched.  The lookbehind/`\s+` enforce
# the name boundary and the lookahead keeps the keyword a standalone token.
_FEAT_CANON_RE = re.compile(r"(?i)(?<=\S)\s+(?:ft|featuring|with)\b\.?(?=\s)")
# Separators inside a featured-artist blob.  Punctuation ("," / "&") always
# splits; word connectors ("x", "vs", "and") only split between two
# non-empty names (see _split_feature_names).
_FEATURE_SEP_RE = re.compile(
    r"\s*(?:,|&|\bx\b|\bvs\.?\b|\band\b)\s*",
    re.IGNORECASE,
)
_PUNCT_SEPARATORS = {",", "&"}
_WS_RE = re.compile(r"\s+")
_PUNCT_EDGE_RE = re.compile(r"^[\s,;:.!?\-–—]+|[\s,;:.!?\-–—]+$")


@dataclass
class NormalizedTrack:
    """Cleaned values for provider search (raw values stay with the caller)."""

    title: str
    artist: str

    def __str__(self) -> str:  # pragma: no cover - debug helper
        return f"{self.artist} - {self.title}" if self.artist else self.title


def norm_key(text: Optional[str]) -> str:
    """Casefold ``text`` and reduce it to whitespace-separated words.

    Used for *comparison purposes only* — original casing is preserved
    everywhere else for display.
    """
    if not text:
        return ""
    lowered = unicodedata.normalize("NFKC", str(text)).casefold()
    words = "".join(ch if ch.isalnum() else " " for ch in lowered)
    return _WS_RE.sub(" ", words).strip()


def token_similarity(a: Optional[str], b: Optional[str]) -> float:
    """Token-overlap similarity in ``[0, 1]`` between two strings.

    Uses :func:`norm_key` (casefolded) so comparison is case-insensitive.
    """
    ta = set(norm_key(a).split())
    tb = set(norm_key(b).split())
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _clean_feature_name(text: str) -> str:
    """Trim edge punctuation/whitespace from one feature-name candidate."""
    return _PUNCT_EDGE_RE.sub("", text).strip()


def _split_feature_names(text: str) -> list[str]:
    """Split a featured-artist blob on common separators.

    Punctuation separators (``,`` / ``&``) always split.  Word connectors
    (``x``, ``vs``, ``and``) only split when they occur *between* two
    non-empty names, so a lone ``X``/``And``/``Vs`` is kept as a name and
    empty entries are never produced.
    """
    names: list[str] = []
    current = ""
    pos = 0
    while True:
        match = _FEATURE_SEP_RE.search(text, pos)
        if match is None:
            break
        before = current + text[pos:match.start()]
        after = text[match.end():]
        left = _clean_feature_name(before)
        separator = match.group(0).strip()
        if separator in _PUNCT_SEPARATORS or (left and _clean_feature_name(after)):
            if left:
                names.append(left)
            current = ""
        else:
            # Not a separator between two names: keep the text verbatim.
            current = before + match.group(0)
        pos = match.end()
    tail = _clean_feature_name(current + text[pos:])
    if tail:
        names.append(tail)
    return names


def _is_decoration(content: str) -> bool:
    """True when a bracket-group's content is pure decoration."""
    key = norm_key(content)
    if not key:
        return True
    for pattern in _DECOR_PATTERNS:
        key = re.sub(rf"(?:^|\s)(?:{pattern})(?=\s|$)", " ", key)
    return not _WS_RE.sub(" ", key).strip()


_OPEN_TO_CLOSE = {"(": ")", "[": "]"}


def _rewrite_bracket_groups(text: str, transform) -> str:
    """Rewrite balanced ``(...)`` / ``[...]`` groups, handling nesting.

    ``transform(content)`` returns ``None`` to keep the group (with nested
    groups already rewritten), ``""`` to drop it, or a replacement string.
    Mismatched delimiters do not pair up; unbalanced openings stay literal.
    """
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch not in _OPEN_TO_CLOSE:
            out.append(ch)
            i += 1
            continue
        stack = [ch]
        j = i + 1
        while j < n and stack:
            current = text[j]
            if current in _OPEN_TO_CLOSE:
                stack.append(current)
            elif current in ")]":
                expected = _OPEN_TO_CLOSE[stack[-1]]
                if current == expected:
                    stack.pop()
            j += 1
        if stack:
            out.append(ch)
            i += 1
            continue
        close = text[j - 1]
        inner = _rewrite_bracket_groups(text[i + 1:j - 1], transform)
        replacement = transform(inner)
        if replacement is None:
            out.append(ch + inner.strip() + close)
        else:
            out.append(replacement)
        i = j
    return "".join(out)


def _artist_name_keys(artist: str) -> set[str]:
    """Normalized full names present in an artist/feature string."""
    keys: set[str] = set()
    full = norm_key(artist)
    if full:
        keys.add(full)
    parts = re.split(r"(?i)\b(?:feat|ft|featuring|with)\b\.?", artist)
    for part in parts:
        for name in _split_feature_names(part):
            key = norm_key(name)
            if key:
                keys.add(key)
    return keys


def _strip_vevo(artist: str) -> str:
    artist = _VEVO_RE.sub(" ", artist)
    return _WS_RE.sub(" ", _PUNCT_EDGE_RE.sub("", artist)).strip()


def _canon_features(artist: str) -> str:
    """Normalize ft./featuring/with separators to a canonical ``feat.`` form.

    Only a whitespace-separated separator that follows an existing name is
    canonicalized, so a leading ``With`` in a band name (e.g. ``With
    Confidence``) and words merely ending in ``ft``/``with`` (e.g. ``Swift``,
    ``Aft``) are kept as-is.
    """
    return _WS_RE.sub(" ", _FEAT_CANON_RE.sub(" feat.", artist)).strip()


def _split_artist_title(title: str, artist: str) -> tuple[str, str]:
    """Handle ``Artist - Title`` embedded in the title field.

    The left side becomes the artist when the artist field is missing/``NA``
    or already resembles it; the title is reduced to the right side.
    """
    match = _SPLIT_RE.match(title)
    if not match:
        return title, artist
    left, right = match.group(1).strip(), match.group(2).strip()
    if not left or not right:
        return title, artist
    artist_missing = artist.strip().casefold() in ("", "na", "none", "null", "unknown")
    if artist_missing:
        return right, left
    # Known artist: only split when the left side really looks like it —
    # otherwise the whole title is kept intact.
    if token_similarity(left, artist) >= 0.5:
        return right, artist
    return title, artist


def normalize_track(title: Optional[str], artist: Optional[str]) -> NormalizedTrack:
    """Extract clean ``title``/``artist`` from raw YouTube Music metadata.

    Steps (order matters):

    1. Split ``Artist - Title`` patterns embedded in the title.
    2. Drop parenthetical/bracketed decorations (``(OFFICIAL VIDEO)``,
       ``(Lyrics)``, ``(HQ)``, ``(Remastered ...)`` ...).
    3. Move featured artists (``(feat. X)``) into the artist field.
    4. Strip ``VEVO`` suffixes and canonicalize feat. separators.
    5. Collapse whitespace and trim edge punctuation.

    Raw values are preserved by the caller; the result is used only for
    provider searches and matching.
    """
    raw_title = (title or "").strip()
    raw_artist = (artist or "").strip()

    title_clean, artist_clean = _split_artist_title(raw_title, raw_artist)

    features: list[str] = []

    def _transform_group(content: str) -> Optional[str]:
        content = content.strip()
        if _is_decoration(content):
            return ""
        feat_match = _FEAT_RE.match(content)
        if feat_match:
            names = _split_feature_names(feat_match.group(1))
            # Keep any non-feat decoration words out; the group is consumed.
            features.extend(names)
            return ""
        return None  # meaningful bracket content (e.g. "(Live at ...)")

    title_clean = _rewrite_bracket_groups(title_clean, _transform_group)

    artist_clean = _strip_vevo(artist_clean)
    artist_clean = _canon_features(artist_clean)
    if features:
        existing = _artist_name_keys(artist_clean)
        extra = [name for name in features if norm_key(name) not in existing]
        if extra:
            # Only prepend "feat." when there is already an artist name; with
            # an empty artist field the feature names stand alone (otherwise a
            # leading "feat." would leak into provider searches).
            if artist_clean:
                artist_clean = f"{artist_clean} feat. {', '.join(extra)}".strip()
            else:
                artist_clean = ", ".join(extra)

    title_clean = _WS_RE.sub(" ", _PUNCT_EDGE_RE.sub("", title_clean)).strip()
    artist_clean = _WS_RE.sub(" ", _PUNCT_EDGE_RE.sub("", artist_clean)).strip()

    # Never return an empty title if the raw one had content.
    if not title_clean:
        title_clean = _WS_RE.sub(" ", _PUNCT_EDGE_RE.sub("", raw_title)).strip()

    return NormalizedTrack(title=title_clean, artist=artist_clean)
