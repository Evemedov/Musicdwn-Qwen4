# PROGRESS — musicdwn review

- **Date:** 2026-12-15
- **Scope:** `SPEC.md`, `musicdwn.py`, and the `musicdwn/` package
- **Status:** review complete; fixes implemented on `dev` (see Implementation status below)
- **Test note:** The original findings below are from static review (except item 1, verified against the live lrclib and lrc.red APIs). `pytest` was installed in `.venv` for the implementation and the full offline suite passes (`155 passed, 1 skipped`).

---

## 1. Double-encoded provider search queries

**Files:** `musicdwn/providers/lrclib.py:48-49`, `musicdwn/providers/lrcred.py:57-58`

Both providers do:

```python
query = quote_plus(f"{title} {artist}".strip())
data = self.get_json(..., params={"q": query})
```

`httpx` encodes query parameters again. For example:

- `quote_plus("Déjà Vu Beyoncé")` produces `D%C3%A9j%C3%A0+Vu+Beyonc%C3%A9`
- `httpx` then sends `q=D%25C3%25A9j%25C3%25A0%2BVu%2BBeyonc%25C3%25A9`
- The server receives literal `%C3%A9`/`+` text instead of the intended characters.

### Live verification

The bug is real, but it is **narrower than initially stated**: simple ASCII queries with only spaces still work because both services appear to treat literal `+` as a separator.

| Query | Raw `params={"q": ...}` | Current `quote_plus` code |
|---|---|---|
| `WE GOT THE MOVES Electric Callboy` | 20 results | 20 results |
| `Don't Start Now Dua Lipa` | 20 results | **0 results** |
| `Déjà Vu Beyoncé` | 20 results | **0 results** |
| `夜に駆ける YOASOBI` | 20 results | **0 results** |
| `AC/DC Back In Black` | 20 results | **0 results** |

lrc.red showed the same pattern: `Déjà Vu Beyoncé` returned hits with the raw query and an empty `hits` list with the double-encoded query.

**Impact:** tracks with apostrophes, accents, slashes, non-Latin scripts, or other punctuation silently fall through to worse providers or report “lyrics: not found”.

**Fix:** pass the raw `f"{title} {artist}"` value to `params` and let `httpx` encode it exactly once. Add a mocked request test that asserts the final query string.

---

## 2. Debug logging leaks credentials

**File:** `musicdwn/cli.py:133`

```python
log.debug("effective config: %s", cfg)
```

The `Config` dataclass contains Subsonic passwords and Jellyfin/Plex tokens, so `--log-level DEBUG` prints secrets.

**Fix:** never log the raw config, or add redacted representations for secret fields.

---

## 3. Sidecar mode is unverified and leaves stale/false-positive lyrics

**Files:** `musicdwn/embed.py:174-195`, `musicdwn/embed.py:209-213`, `musicdwn/cli.py:205-212`

Problems:

1. `embed_lyrics()` returns immediately in sidecar mode, before `verify()` runs. This contradicts `SPEC.md` §2.6.
2. `_embed_sidecar()` uses plain `write_text()`. Disk-full, permission, or other OS errors raise `OSError`, not `EmbedError`. The CLI catches only `EmbedError`, so the whole run crashes with a traceback instead of printing `EMBED FAILED` and a summary.
3. Switching lyric type leaves the previous sidecar behind:
   - old `.lrc` remains when a new `.txt` is written;
   - old `.txt` remains when a new `.lrc` is written.
4. `has_lyrics()` treats **any** adjacent `.lrc` or `.txt` file as lyrics, even an unrelated text file or a leftover sidecar from a previous copy.
5. Sidecar writes are not atomic; a failed/interrupted write can leave a truncated file.

**Fix:** wrap sidecar writes in `EmbedError`, remove the opposite sidecar suffix, write through a temporary file plus `os.replace()`, verify the result, and make `has_lyrics()` stricter about which sidecars count.

---

## 4. Raw LRC can be embedded as one “synced” line

**Files:** `musicdwn/providers/plex.py:108-116`, `musicdwn/providers/lrclib.py:91-97`, `musicdwn/providers/ytmusic.py:131-134`

Some fallback paths classify timestamped text as `SYNCED` but store the entire document in one `LyricsLine(start=0.0)`.

When `Lyrics.to_lrc()` renders that, it prepends a timestamp to the whole multi-line payload, producing corrupted output such as:

```text
[00:00.00][00:12.00]First line
[00:20.00]Second line
```

Plex has this bug clearly. lrclib and YouTube Music have the same pattern if their “plain” fallback text happens to contain timestamps.

**Fix:** centralize text classification. Any timestamp-bearing text should go through `lyrics_from_lrc()` / `parse_lrc()`. Only genuinely untimed text should become a single `PLAIN` line.

---

## 5. `--no-lyrics` is inconsistent and misreports results

**File:** `musicdwn/cli.py:143-170`, `musicdwn/cli.py:182-187`, `musicdwn/cli.py:230-233`

Problems:

1. Fresh downloads increment `n_embedded`, so the final summary counts them as “with lyrics” even though lyrics were skipped.
2. On a re-run, the skipped branch still calls `has_lyrics()` and increments `n_no_lyrics`. Re-running an instrumental with `--no-lyrics` therefore exits `1`, even though the user explicitly asked to skip lyrics.
3. The summary line `downloaded (lyrics skipped)` is not part of the documented output contract.

**Fix:** treat `no_lyrics` as a distinct outcome. Do not inspect or count lyrics at all in that mode. Only download/embed failures should affect the exit code.

---

## 6. Normalization fails for Unicode, hyphenated artists, and `with`

**File:** `musicdwn/normalize.py`

Problems:

1. `norm_key()` uses `[^a-z0-9]`, so Cyrillic, CJK, accented, and other Unicode text becomes empty. Similarity scoring and comparisons then fail.
2. `_SPLIT_RE` excludes hyphens from the left-hand artist side. Titles such as `Jay-Z - Song` or `Twenty-One Pilots - Song` are not split when artist metadata is missing.
3. `_FEAT_RE` matches `with` anywhere inside brackets:
   - `(Dance with Me)` becomes title `Dance` and featured artist `Me`;
   - `(with strings)` becomes a featured artist.
4. The duplicate-feature check compares a full normalized name against a set of individual tokens, so multi-word duplicates are usually not detected.
5. Bracket parsing does not handle nested parentheses and can pair mismatched `(` / `]`.

**Fix:** use Unicode-aware normalization, allow hyphens inside the left side while still finding the separator, restrict feature detection to bracket groups that start with `feat.`/`ft.`/`featuring`/`with`, and compare normalized full names correctly.

---

## 7. Configuration and filesystem errors escape the clean CLI exit path

**Files:** `musicdwn/config.py:83-91`, `musicdwn/config.py:188-197`, `musicdwn/downloader.py:177-179`, `musicdwn/providers/__init__.py:71-75`

Problems:

1. `duration_tolerance` accepts negative, `NaN`, and infinite values. A negative or `NaN` tolerance silently rejects timed candidates.
2. Malformed config structure/types (non-table section, non-list provider order, non-string path) raise `TypeError`/`AttributeError` instead of `ConfigError`.
3. `load_toml()` catches only `TOMLDecodeError`; permission errors and directories passed as config files escape.
4. `download()` calls `output_dir.mkdir()` before its `try` block, so an unwritable output path produces an uncaught traceback.
5. Unknown provider names are only warned about and skipped. A typo can turn into a successful-looking “lyrics not found” run.
6. Duplicate provider names are allowed, causing duplicate requests.
7. `--version` is detected by scanning raw `argv`, so a value like `--outtmpl --version` prints the version instead of running the command.

**Fix:** validate all config types/ranges in one strict step, reject non-finite/negative tolerance, wrap filesystem setup errors, treat unknown providers as configuration errors, deduplicate provider names, and make `--version` a proper Typer option/callback.

---

## 8. Provider-specific correctness and security issues

### Plex

**File:** `musicdwn/providers/plex.py`

- The token is put in query parameters (`plex.py:43,88`) even though the spec says `X-Plex-Token` header. Query-string tokens leak into URLs, logs, proxies, and history.
- `/library/sections/all/all` looks suspect and needs live validation against a real Plex server.
- `originalTitle` is preferred over `grandparentTitle` for artist, which is probably wrong for Plex music metadata. Needs verification.
- LRC is wrapped as one synced line (see item 4).

### Kugou

**File:** `musicdwn/providers/kugou.py`

Likely non-functional:

- `kugou.py:80-84` sends the song hash as `keyword`, rather than searching by song name (with the hash as a separate parameter where supported).
- `kugou.py:106-109` passes the download endpoint’s `content` directly to the LRC parser. That endpoint normally returns base64-encoded content, which must be decoded first.
- Uses plain HTTP endpoints (`http://mobilecdn.kugou.com`, `http://lyrics.kugou.com`).

### Subsonic / Jellyfin / Plex configuration

**Files:** `subsonic.py:24-25`, `jellyfin.py:44-45`, `plex.py:33-34`

`configured()` only checks for a URL, not required username/password/token. This contradicts the spec’s “unconfigured server providers are simply not attempted” and causes failed requests/retries for partially configured servers.

### YouTube Music

**File:** `musicdwn/providers/ytmusic.py`

- `min_interval` is declared but never used.
- Requests bypass the base `Provider` retry/backoff/timeout layer.
- Direct source lookup does not fall back to metadata search when the source video has no lyrics.

### Spotify

**File:** `musicdwn/providers/spotify.py`

- It always returns `None` from `fetch_lyrics()`, yet is enabled by default before working providers.
- This costs one request and a 2-second throttle delay per track while never producing lyrics.
- Its regex picks the first embedded track ID without checking title/artist relevance.

### Matching quality

**File:** `musicdwn/providers/__init__.py:129-151`

- There is no minimum title/artist similarity threshold.
- Candidates with unknown duration always pass the duration filter.
- An unrelated candidate can therefore win by score alone.
- Provider caches are per-track, not per-run. Transient failures can also be cached permanently for the lifetime of a provider instance.

---

## 9. Metadata verification is weaker than documented

**File:** `musicdwn/metadata.py`

Problems:

1. `_verify_written()` only checks that a few tag keys exist, not their values, and does not verify artist, album, date, or track number.
2. `has_basic_metadata()` treats a present-but-empty title tag as complete, blocking backfill.
3. `_write_link_only()` has no ffprobe/read-back-value verification.
4. MP3 track numbers use mutagen’s non-standard `TRK` frame rather than the standard ID3 `TRCK` frame. Many players expect `TRCK` in ID3v2.3/4.
5. Metadata writes are in-place; a failed save can leave partially updated tags. For a real music library, a temporary copy plus replace (or at least stronger recovery/verification) would be safer.
6. Thumbnail selection takes the last JPEG/PNG URL in the list rather than explicitly choosing the highest-resolution image.

**Fix:** verify exact values for every field, treat empty tags as missing, use `TRCK`, and make writes/verification consistent across all containers.

---

## 10. Parser and rendering bugs

**Files:** `musicdwn/providers/models.py`, `musicdwn/providers/parsing.py`

1. `format_timestamp()` does not carry rounding:
   - `59.999` formats as `[01:60.00]`, which is invalid LRC.
2. `parse_tlayered()` joins tokens with spaces and never sets `no_space_before`:
   - CJK lyrics get spaces inserted between characters;
   - split word fragments lose their original spacing.
3. TTML classification can falsely produce `WORD`:
   - any `<span>` is treated as a timed word, even if it has no `begin`/`end`;
   - styling spans can upgrade line-synced lyrics to word-synced.
4. Enhanced LRC is not detected as `WORD`; `classify_text()` only looks for line timestamps.
5. `parse_lrc()` rejects valid one-digit-second timestamps such as `[0:12.00]`.
6. `parse_ttml_time()` accepts malformed values such as negative times or four-part clock strings.

**Fix:** round timestamps before splitting minutes/seconds, preserve whitespace semantics in `tlayered`, require real word timing for TTML `WORD`, recognize enhanced LRC, and tighten time parsing.

---

## 11. Provider lifecycle and CLI robustness

**Files:** `musicdwn/providers/__init__.py`, `musicdwn/cli.py`

1. If `search_for_source()` raises, the provider is marked exhausted without trying the normal metadata `search()`.
2. `find_lyrics()` creates a fresh cache for every track, so repeated tracks re-fetch lyrics.
3. `LrcRedProvider._track_cache` and Subsonic’s cache store transient failures permanently, preventing later retry.
4. `provider.close()` is not guarded in the CLI `finally` block. An exception there aborts before the summary and exit code.
5. Provider search/fetch failures are logged, but there is no aggregated diagnostic showing which providers were unavailable and why.

**Fix:** separate source and metadata lookup fallback, use a run-scoped cache, avoid caching transient failures (or give them a short TTL), guard shutdown, and summarize provider failures in the final report.

---

## 12. Documentation drift

**Files:** `SPEC.md`, `README.md`, `musicdwn/embed.py`, `musicdwn.example.toml`

1. `embed.py` still documents the old `SYNCEDLYRICS`/`LYRICS_WORD` tag scheme, while the implementation intentionally writes one unified `LYRICS` tag.
2. `SPEC.md` claims sidecar verification, per-provider retries/throttling, and result caching that are not fully implemented.
3. Log-level ranges differ slightly between `SPEC.md`, the CLI help, and `musicdwn.example.toml` (`CRITICAL` is accepted but not consistently documented).
4. Provider behavior and limitations should be re-checked against the code after the fixes above.

---

## Open design question: remove Subsonic, Jellyfin, and Plex?

**Recommendation:** if you do not actually use a personal media server, remove these three providers for now. They are not needed for the YouTube Music workflow or the acceptance tests, and they currently add:

- unverified external API assumptions;
- credential/config complexity;
- a larger default provider order and more startup/skip noise;
- Plex token handling that currently leaks credentials in query strings;
- likely-broken Plex and server-provider behavior that would need real integration tests.

They can be restored from git history later if needed.

If removed, update together:

- delete `musicdwn/providers/subsonic.py`, `jellyfin.py`, and `plex.py`;
- remove their imports, registry entries, and default-order entries from `providers/__init__.py`;
- simplify `Config`, `ServerConfig`, and `provider_settings()` in `config.py`;
- remove the server sections from `musicdwn.example.toml`;
- update `README.md`, `SPEC.md` §2.5/§2.8, and the repository layout.

**Alternative:** keep the code but remove the three providers from the default order and require an explicit `--provider subsonic` / `--provider jellyfin` / `--provider plex` opt-in. This preserves the implementation while avoiding unconfigured attempts and default-order noise. They would still need real integration tests before being considered supported.

**Decision:** **removed** (2026-12-15). Subsonic, Jellyfin, and Plex are
deleted from the implementation, registry, default provider order, config,
and documentation. They can be restored from git history if needed later.
The fixes below are implemented on the `dev` branch, starting with this
removal.

---

## Suggested fix order

1. Correct provider query encoding and add mocked URL tests (item 1).
2. Stop credential logging (item 2).
3. Fix sidecar error handling, stale sidecars, and verification (item 3).
4. Centralize LRC/plain classification to prevent corrupted synced lyrics (item 4).
5. Fix `--no-lyrics` counting and exit semantics (item 5).
6. Fix Unicode/hyphen/feature normalization (item 6).
7. Tighten configuration validation and clean exit paths (item 7).
8. Decide whether to remove or explicitly opt-in the server providers.
9. Strengthen metadata verification and use `TRCK` (item 9).
10. Fix parser/rendering edge cases (item 10).
11. Add provider lifecycle, caching, and CLI robustness fixes (item 11).
12. Reconcile `SPEC.md` and README with the final behavior (item 12).

---

## Implementation status (2026-12-15)

- [x] Item 1 — raw provider query params (httpx encodes once); mocked exact
      query-string tests in `tests/test_providers_extra.py`.
- [x] Item 2 — debug config log redacts/omits config secrets; CLI test asserts
      cookie path is not leaked.
- [x] Item 3 — atomic sidecar writes with `EmbedError` wrapping, opposite
      suffix removal, readback verification, xattr-marked/parsed sidecars;
      tests in `tests/test_embed_extra.py`.
- [x] Item 4 — centralized `lyrics_from_text()` classification, enhanced LRC
      parsing, no single-line timestamp corruption; parser/provider tests.
- [x] Item 5 — `--no-lyrics` distinct skipped outcome, no lyric inspection or
      counting, exit 0 unless download/embed failure; CLI tests.
- [x] Item 6 — Unicode normalization, hyphenated artist splits, start-anchored
      feature detection, nested/mismatched bracket handling; extra tests.
- [x] Item 7 — strict config types/ranges, non-negative finite tolerance,
      filesystem error wrapping, unknown/duplicate provider handling, eager
      `--version`; tests in `tests/test_config_extra.py`.
- [x] Item 8 — server providers removed (decision above); Kugou HTTPS/keyword/
      base64 fixes, Spotify opt-in/relevance, YT Music throttled/retrying
      calls and source fallback, relevance threshold.
- [x] Item 9 — exact-value verification for all fields/containers, empty-title
      handling, standard `TRCK`, atomic temp-copy/replace, explicit thumbnail
      resolution selection; tests in `tests/test_metadata_extra.py`.
- [x] Item 10 — timestamp rounding carry, semantic `tlayered` spacing, timed
      spans for TTML `WORD`, enhanced LRC detection, stricter times; tests in
      `tests/test_parsing_extra.py`.
- [x] Item 11 — source/metadata fallback, run-scoped/provider cache without
      caching failures, guarded `close()`, aggregated provider diagnostics;
      provider and CLI tests.
- [x] Item 12 — `SPEC.md`, `README.md`, `musicdwn.example.toml`, and
      `embed.py` documentation reconciled with final behavior.
- [x] Follow-up — stale download-archive entries whose output file is missing
      are pruned atomically and re-downloaded in the same run; tests in
      `tests/test_downloader_extra.py`.

---

## Test coverage to add with the fixes

- Mocked HTTP tests asserting exact query strings for lrclib and lrc.red, including apostrophes and Unicode.
- Sidecar tests for write failures, stale opposite-suffix files, unrelated `.txt` files, and atomic replacement.
- Classification tests proving timestamped text never becomes a single synced line.
- CLI tests for `--no-lyrics` on fresh downloads and re-runs, including exit codes and summary counts.
- Normalization tests for CJK/Cyrillic/accented text, hyphenated artists, `(with ...)`, and nested brackets.
- Config tests for negative/NaN tolerance, wrong TOML types, unknown/duplicate providers, unreadable config paths, and unwritable output directories.
- Metadata tests for exact tag values, empty-title backfill, standard `TRCK`, and failure recovery.
- Parser tests for 59.999-second timestamp carry, CJK `tlayered`, TTML spans without timing, and enhanced LRC.
- Provider tests for Plex headers, Kugou base64 decoding, YT Music fallback, and transient cache failures.
