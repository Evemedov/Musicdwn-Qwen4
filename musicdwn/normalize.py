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
)

# "feat. X" / "ft. X" / "featuring X" / "with X" inside a decoration group.
# The optional-dot form is matched explicitly because "\b" does not fire
# between "." and a following space.
_FEAT_RE = re.compile(r"(?i)\b(?:feat|featuring|ft|with)\b\.?\s+(.+)$")

# "Artist - Title" / "Artist – Title" / "Artist — Title"
_SPLIT_RE = re.compile(r"^\s*([^|–—-]{1,80}?)\s+[-–—]\s+(.+)$")

_VEVO_RE = re.compile(r"(?i)\bvevo\b")
_FEAT_CANON_RE = re.compile(r"(?i)\b(?:ft|featuring|with)\b\.?")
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
    lowered = text.casefold()
    words = re.sub(r"[^a-z0-9]+", " ", lowered)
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


def _split_feature_names(text: str) -> list[str]:
    """Split a featured-artist blob on common separators."""
    parts = re.split(r"\s*(?:,|&|\bx\b|\bvs\.?\b|\band\b)\s*", text, flags=re.IGNORECASE)
    names = []
    for part in parts:
        cleaned = _PUNCT_EDGE_RE.sub("", part).strip()
        if cleaned:
            names.append(cleaned)
    return names


def _is_decoration(content: str) -> bool:
    """True when a bracket-group's content is pure decoration."""
    key = norm_key(content)
    if not key:
        return True
    for pattern in _DECOR_PATTERNS:
        key = re.sub(rf"(?:^|\s)(?:{pattern})(?=\s|$)", " ", key)
    return not _WS_RE.sub(" ", key).strip()


def _strip_vevo(artist: str) -> str:
    artist = _VEVO_RE.sub(" ", artist)
    return _WS_RE.sub(" ", _PUNCT_EDGE_RE.sub("", artist)).strip()


def _canon_features(artist: str) -> str:
    """Normalize feat./ft./with separators to a canonical ``feat.`` form."""
    return _WS_RE.sub(" ", _FEAT_CANON_RE.sub("feat.", artist)).strip()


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

    def _transform_group(m: "re.Match[str]") -> str:
        content = m.group(1).strip()
        feat_match = _FEAT_RE.search(content)
        if feat_match:
            names = _split_feature_names(feat_match.group(1))
            # Keep any non-feat decoration words out; the group is consumed.
            features.extend(names)
            return ""
        if _is_decoration(content):
            return ""
        return m.group(0)  # meaningful bracket content (e.g. "(Live at ...)")

    title_clean = re.sub(r"[(\[]([^)\]]*)[)\]]", _transform_group, title_clean)

    artist_clean = _strip_vevo(artist_clean)
    artist_clean = _canon_features(artist_clean)
    if features:
        existing = set(norm_key(artist_clean).split())
        extra = [name for name in features if norm_key(name) not in existing]
        if extra:
            artist_clean = f"{artist_clean} feat. {', '.join(extra)}".strip()

    title_clean = _WS_RE.sub(" ", _PUNCT_EDGE_RE.sub("", title_clean)).strip()
    artist_clean = _WS_RE.sub(" ", _PUNCT_EDGE_RE.sub("", artist_clean)).strip()

    # Never return an empty title if the raw one had content.
    if not title_clean:
        title_clean = _WS_RE.sub(" ", _PUNCT_EDGE_RE.sub("", raw_title)).strip()

    return NormalizedTrack(title=title_clean, artist=artist_clean)
