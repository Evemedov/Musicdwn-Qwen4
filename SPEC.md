# SPEC — musicdwn

A Python 3.11+ CLI tool that downloads music from **YouTube Music** (via
`yt-dlp` as a library), embeds **synchronized lyrics** from multiple
providers into the audio files, and writes full **descriptive metadata**
(title/artist/album/date/track + cover art) into every download. Target
platform: Linux (Arch).

This document is the agreed contract for the end result: what the app does,
what it deliberately does *not* do, and how we know each feature is ready.

---

## 1. Tech stack (fixed)

| Concern        | Choice                                              |
|----------------|-----------------------------------------------------|
| Downloading    | `yt-dlp` **as a library** (not the CLI binary)      |
| Tagging        | `mutagen`                                           |
| HTTP           | `httpx`                                             |
| CLI            | `typer`                                             |
| Config         | TOML file (`tomllib`, stdlib)                       |
| Logging        | stdlib `logging`, default level `WARNING`           |
| Media tools    | `ffmpeg` (conversion), `ffprobe` (verification)     |
| JS runtime     | `deno` (or `node`/`bun` if present) + `remote_components=['ejs:github']` for YouTube signature solving |

Python 3.11+ required (`tomllib`). Virtualenv lives at `.venv/`.

---

## 2. Features & definition of done

### 2.1 Audio downloading

**What it does**

- Accepts YouTube Music **track, album, and playlist** URLs.
- Downloads best audio and post-processes with `FFmpegExtractAudio` so the
  final container is **always** one mutagen can read: `.opus`, `.m4a` or
  `.mp3` — never `.webm`.
- Format selection: `opus` (native remux, default), `m4a` (AAC), `mp3`.
  Selected via CLI flag or config.
- Optional Netscape `cookies.txt` for age/region-restricted content.
- **Idempotent downloads** via a yt-dlp download archive
  (`<output_dir>/.musicdwn_archive.txt`). Re-running never re-downloads.
  `--force` bypasses the archive.
- Playlists are processed **sequentially**; a per-track failure (removed
  video, extraction error) is reported and the run **continues** with the
  next track. It never crashes the whole run.

**Implementation note (agreed):** two `yt_dlp.YoutubeDL` instances per run —
a *metadata pass* without the archive (yt-dlp's `extract_info` returns `None`
for archived URLs and silently drops archived playlist entries, which would
hide tracks from the summary) and a *download pass* with the archive, using
`process_ie_result` per entry so yt-dlp records the archive itself.

**Done when**

- [x] Unit/integration: `--force` off → second run of the same URL reports
      every entry as `skipped (already downloaded, …)` with correct metadata.
- [x] `--force` re-downloads and overwrites.
- [x] A playlist with one broken entry still completes the rest.
- [x] All output files open in mutagen and report sane durations.

### 2.2 Output paths & filenames

**What it does**

- Default output directory: `musics/` next to the entry script
  (override with `-o/--output` or config).
- Filenames/dirs built **exactly** with yt-dlp's `paths` + `outtmpl`
  semantics — `%`-escaping, restricted filenames and sanitization behave
  like `yt-dlp -o`. Default template: `%(artist)s/%(title)s.%(ext)s`.
- Overridable via `--outtmpl` / `MUSICDWN_OUTTMPL` / config `outtmpl`.

**Done when**

- [x] Template placeholders resolve; literal `%%` works; nested fields work.
- [x] Files for tracks whose artist metadata is missing land in yt-dlp's
      standard `NA` fallback directory (expected yt-dlp behavior).

### 2.3 Title/artist normalization (before any lyrics search)

**What it does** — a standalone, unit-tested function
(`musicdwn/normalize.py`) that cleans metadata for *search only*; original
values are kept for filenames and display:

- Strip decorations: `(Official Video)`, `(Lyrics)`, `(HQ)`, `(Remastered
  …)`, `(feat. X)` and similar bracketed noise.
- Move featured artists out of the title into the artist field
  (`feat.` / `ft.` / `with.` variants, with/without dot).
- Split `Artist - Title` titles when the left side plausibly is the artist
  (similarity check against known artist to avoid false splits).
- Strip `VEVO`/channel suffixes; collapse whitespace; casefold for
  comparison only.

**Done when**

- [x] `tests/test_normalize.py` covers decorations, feat. handling,
      dash-split policy, VEVO, whitespace, casefolding. All pass.

### 2.4 Lyrics search & strict type priority

**What it does**

- Strict priority per track: **WORD-synced > SYNCED (LRC) > PLAIN**.
- Providers are walked in configured order; **the first provider that yields
  the sought type stops the search**. Types are never mixed across
  providers: if a provider only has plain lyrics while we seek word-synced,
  it is skipped, not downgraded.
- Within a provider, candidate matches are disambiguated by **duration**
  (tolerance default 10 s, configurable).
- Fetched results are cached per (provider, external id).
- `--no-lyrics` skips the whole search phase.

**Done when**

- [x] `tests/test_priority.py` proves: exact-type matching only, first-hit
      stops search, no cross-provider type mixing, duration tolerance used.

### 2.5 Providers (order configurable)

Default order: `subsonic → jellyfin → plex → spotify → ytmusic → lrcred →
lrclib → kugou → netease` (config `providers.order`, `--provider` flags, or
`MUSICDWN_PROVIDERS`).

| Provider   | Mechanism                                                        | Notes |
|------------|------------------------------------------------------------------|-------|
| subsonic   | getLyrics API                                                    | needs url+user(+pass/token) |
| jellyfin   | REST API, `X-Emby-Token`                                         | needs url+token |
| plex       | REST with `X-Plex-Token`                                         | needs url+token |
| spotify    | `open.spotify.com` web scraping                                  | **experimental, isolated, best-effort** |
| ytmusic    | `ytmusicapi` — resolves the known source video id directly (`get_watch_playlist` → `get_lyrics`) | search by title/artist only as fallback when no source id is available |
| lrcred    | `lrc.red` — TTML **word-level** sync                             | custom contact User-Agent required; ISRC-based |
| lrclib     | v2 API (`/api/v2/search`, `/api/get/<id>`)                       | plain + LRC |
| kugou      | search API                                                       | often returns empty candidates |
| netease    | search + lyric-by-id                                             | search frequently blocked (-462/encrypted); lyric-by-id works |

Every provider has: timeouts, retries with **exponential backoff**, and rate
limiting (min interval). A broken/unconfigured/blocked provider is **logged
and skipped — it never crashes the run**. Unconfigured server providers
(subsonic/jellyfin/plex) are simply not attempted.

**Done when**

- [x] Each provider module raises `ProviderUnavailable` on config/blocked
      failures; orchestration logs and continues.
- [x] `lrcred` yields word-synced lyrics for a known ISRC (acceptance #2).
- [x] kugou/netease blocked responses degrade gracefully (no exceptions
      escape to the CLI).

### 2.6 Embedding

**What it does** — two modes (`--embed-mode` / config, default `metadata`):

- **metadata**: lyrics go inside the file. All lyric types share the single
  tag name `LYRICS` (the *content* distinguishes them — enhanced LRC with
  word timestamps for word-synced, timestamped LRC for line-synced, raw
  text for plain):
  - opus → `LYRICS` Vorbis comment;
  - mp3 → `USLT` (plain/synced) or `TXXX` (word-synced);
  - m4a → freeform atom `----:com.apple.iTunes:LYRICS`
    (`MP4FreeForm`, UTF8) — **without corrupting the file**.
  - Legacy tag names (`SYNCEDLYRICS`, `LYRICS_WORD`) written by older
    versions are still recognised on read-back and removed when a file is
    re-embedded.
- **sidecar**: writes `.lrc` (synced/word) or `.txt` (plain) next to the
  audio file; the audio file itself stays untouched.

After embedding, a **readback verification** runs (mutagen re-open; `ffprobe`
on the container) so a corrupt write is reported as a failure, not silently
accepted.

Descriptive tags and cover art are written separately from lyrics — see
§2.7; the two coexist in the same file.

**Done when**

- [x] Embedded tags verified by independent mutagen/ffprobe reads
      (acceptance #1 and #2 include this).
- [x] m4a round-trip does not corrupt the file (ffprobe still parses it).
- [x] Sidecar mode produces a parseable `.lrc`/`.txt`.

### 2.7 File metadata (tags + cover art)

**What it does** — `musicdwn/metadata.py` writes descriptive tags and cover
art directly with mutagen (not via yt-dlp postprocessors), one code path for
every download result:

- **Always written on download**, independent of `--embed-mode` /
  `--no-lyrics`:

  | Field     | opus (Vorbis)          | mp3 (ID3v2)   | m4a (iTunes)   |
  |-----------|------------------------|---------------|----------------|
  | title     | `TITLE`                | `TIT2`        | `©nam`         |
  | artist    | `ARTIST`               | `TPE1`        | `©ART`, `aART` |
  | album     | `ALBUM`                | `TALB`        | `©alb`         |
  | date      | `DATE` (ISO)           | `TDRC`        | `©day` (year)  |
  | track no. | `TRACKNUMBER`          | `TRK`/`TRCK`  | `trkn`         |
  | cover     | `metadata_block_picture` ( FLAC picture, type 3 ) | `APIC` | `covr` |
  | link      | `LINK`                 | `WXXX` (desc `LINK`) | `----:com.apple.iTunes:LINK` |

- **Value sourcing** from the yt-dlp info dict: `artist` falls back to
  uploader/channel when no artist metadata exists; the YTM string `track`
  field is ignored unless it parses as an int; `upload_date` (`YYYYMMDD`)
  becomes an ISO date; track number/total come from
  `playlist_index`/`playlist_count`; the `link` tag holds the source URL
  (`webpage_url`).
- **Cover art**: fetched over httpx, preferring the highest-quality
  JPEG/PNG thumbnail; YouTube's default WebP is converted to JPEG with
  ffmpeg. No ffmpeg (or no thumbnail) → text tags are still written, cover
  skipped with a warning.
- **Backfill**: on re-runs, skipped (already-downloaded) files are tagged
  **only when they lack a title tag**; tagged files keep their other tags
  but still get a missing `link` tag appended, so older files are enriched
  without being rewritten. Fresh downloads always rewrite tags.
- Write is **read-back verified** (mutagen re-open + ffprobe container
  check). Failures are logged as warnings and never change exit codes —
  lyrics remain the exit-code contract.
- Metadata tags and lyrics tags coexist in the same file (verified per
  container).

**Done when**

- [x] `tests/test_metadata.py` (offline, ffmpeg-generated fixtures): info
      extraction/fallbacks, thumbnail preference, image dimension parsing,
      webp→jpeg conversion, writer + read-back for all three containers,
      backfill/overwrite semantics, cover fetch, metadata+lyrics
      coexistence, repeated-embed frame hygiene.
- [x] Opt-in `tests/test_e2e_tags.py` (`MUSICDWN_E2E=1`): a real download
      produces a file with `TITLE`/`ARTIST`/`ALBUM`/`DATE` and embedded
      `metadata_block_picture`.
- [x] Re-running an old, untagged file backfills tags while preserving
      existing lyrics tags (verified against the live archive).

### 2.8 Configuration

**Precedence (fixed):** CLI flags **>** environment variables **>** TOML
file **>** built-in defaults. No secrets hardcoded; credentials come from
config file or env (`SUBSONIC_URL/USERNAME/PASSWORD/TOKEN`, likewise
`JELLYFIN_*`, `PLEX_*`; env vars for general settings are
`MUSICDWN_OUTPUT_DIR`, `MUSICDWN_OUTTMPL`, `MUSICDWN_FORMAT`,
`MUSICDWN_COOKIES`, `MUSICDWN_EMBED_MODE`, `MUSICDWN_PROVIDERS`,
`MUSICDWN_LOG_LEVEL`, `MUSICDWN_DURATION_TOLERANCE`).

Relative paths resolve against the config file's directory (CWD if no file).
Invalid values (bad format, bad log level, missing cookies file, bad TOML)
are configuration errors → exit code 2 with a clear message.

**Done when**

- [x] `musicdwn.example.toml` documents every key.
- [x] Precedence demonstrated: flag beats env beats file beats default.

### 2.9 CLI & exit codes

```
musicdwn download <url> [options]

  -o, --output DIR          output directory
  -T, --outtmpl TEMPLATE    yt-dlp output template
  -f, --format F            opus | m4a | mp3
  --cookies FILE            Netscape cookies.txt
  --embed-mode M            metadata | sidecar
  --provider NAME           override provider order (repeatable)
  --duration-tolerance S    match disambiguation tolerance (seconds)
  --force                   re-download despite archive
  --no-lyrics               download only
  --config FILE             TOML config
  --log-level L             DEBUG | INFO | WARNING | ERROR
  --version
```

Output contract:

- One **summary line per track**: `[i/N] Artist - Title | <status> | <path>`
  where status is `lyrics: <type> (<provider>) → <mode>`,
  `lyrics: not found`, `skipped (already downloaded, lyrics present|no
  lyrics)`, `FAILED: <reason>` or `EMBED FAILED: <reason>`.
- Final line: `Summary: N entries — D downloaded, S skipped, E with lyrics,
  X without lyrics, F failed.`

**Exit codes (fixed):**

| Code | Meaning |
|------|---------|
| 0    | everything succeeded (all tracks have lyrics or were already done with lyrics) |
| 1    | partial: downloads fine, but at least one track finished **without lyrics** |
| 2    | error: download/embed failure, fatal config error, or nothing processed |

**Done when**

- [x] Exit codes observed in the acceptance runs below (0, 0, 1).
- [x] Per-track summary lines printed for playlists; run continues past
      failures.

---

## 3. Acceptance tests (the agreed finish line)

All three must pass against the live services.

### #1 — clean single track: `https://music.youtube.com/watch?v=D1NdGBldg3w`

"Electric Callboy - WE GOT THE MOVES (OFFICIAL VIDEO)" (artist metadata is
empty → exercises the `Artist - Title` split and decoration stripping).

- **Pass:** downloads to `musics/NA/…opus`, lyrics found (lrclib, synced
  LRC), embedded as `LYRICS`, readback verified, **exit 0**.
- **Re-run:** every entry reported `skipped (already downloaded, lyrics
  present)`, **exit 0**, no new download.

### #2 — word-synced lyrics: `https://music.youtube.com/watch?v=XFyoMu9K6ng`

"Pretty and Depressed" by PiNKII (~153 s).

- **Pass:** lyrics **must** come back **word-synced from lrc.red**
  (TTML), embedded as enhanced LRC in `LYRICS`, readback shows
  word-level timestamps, **exit 0**.

### #3 — playlist: `https://music.youtube.com/playlist?list=PLQTXtp-8VDPc`

6-track Ace Combat 8 OST playlist (instrumental — lyrics genuinely absent).

- **Pass:** all 6 tracks download sequentially, one summary line each,
  `lyrics: not found` reported per track, **no crashes**, **exit 1**
  (partial, correct semantics: downloads fine, lyrics missing).
- **Re-run:** all 6 `skipped (already downloaded, no lyrics)`, **exit 1**.

### Standing checks

- `pytest tests/` — all unit tests green (normalization, parsers, priority,
  metadata/tagging).
- Opt-in network test: `MUSICDWN_E2E=1 pytest tests/test_e2e_tags.py`
  proves a real download lands with full tags + cover art.
- Every produced file re-openable by mutagen; containers parse with ffprobe.

---

## 4. Limitations (agreed, by design)

1. **YouTube Music only.** No SoundCloud/Bandcamp/etc. Other sources would
   need new extractors; out of scope.
2. **YTM playlists/albums are redirected to regular YouTube** by yt-dlp
   (`[youtube:tab]` warning). Consequences: `artist` metadata is often
   missing → files land in the `NA/` directory (yt-dlp's standard template
   fallback); some YTM-only metadata is unavailable. Track URLs on
   music.youtube.com keep full artist metadata.
3. **Lyrics availability is not guaranteed.** If no provider has a match of
   the sought type within the duration tolerance, the track is reported
   `lyrics: not found` and the run exits 1 — this is success-with-caveat,
   not an error. Instrumental tracks will never have lyrics.
4. **Strict type priority means no mixing.** A track whose best available
   lyrics are plain will not get a word-synced file from another provider if
   an earlier provider only offered plain — search stops at the first exact
   type hit; if no provider offers the top type, it falls to the next type
   in the whole provider list, in order.
5. **spotify provider is experimental scraping** of open.spotify.com
   (client-rendered, no public API). It is isolated in its own module and
   degrades to "skipped" on any failure. It may stop working at any time.
6. **kugou/netease are region/anti-bot sensitive.** Search endpoints
   frequently return encrypted or `-462` responses; those are logged and
   skipped. netease lyric-by-id works when an id is known.
7. **lrc.red etiquette:** a custom contact User-Agent is mandatory and
   requests are rate-limited; abusing it gets the client blocked.
8. **Sequential downloads only.** No parallelism — deliberate, to be polite
   to YouTube and to keep per-track summaries deterministic.
9. **Formats are opus/m4a/mp3 only.** Raw `.webm`/`.m4a`-passthrough is
   never emitted; everything passes through ffmpeg. `ffmpeg`/`ffprobe` must
   be installed.
10. **State is just the archive file.** No database; idempotency = one text
    file per output directory. Deleting it re-enables downloads (files are
    then re-fetched unless `--force` logic is adjusted).
11. **YouTube protections evolve.** Signature solving needs a JS runtime
    (deno preferred) and `remote_components=['ejs:github']`; if YouTube
    changes things, yt-dlp updates — not our code — must keep up. Age/region
    gating requires a valid `cookies.txt`.
12. **No interactive prompts.** Fully scriptable: flags/config/env in, exit
    codes and summary lines out.
13. **Cover art needs ffmpeg for WebP.** YouTube serves thumbnails as WebP
    by default; without ffmpeg the cover is skipped (warning logged) and only
    text tags are written. Highest-quality JPEG/PNG thumbnail wins when
    present.
14. **m4a dates are year-only.** iTunes `©day` convention stores `YYYY`;
    full ISO dates go into Vorbis `DATE` / ID3 `TDRC`.
15. **Track numbers come from playlists only** (`playlist_index` /
    `playlist_count`). Single tracks carry no track number.
16. **Artist falls back to uploader/channel** when the source provides no
    artist metadata (common for YTM playlists redirected to regular YouTube,
    see limitation 2).
17. **Legacy lyric tags are recognised, not migrated in place.** Files written
    by older versions carry `SYNCEDLYRICS`/`LYRICS_WORD` tags; these still
    count as "lyrics present" on re-runs, but are only renamed when the file
    is actually re-embedded (`--force`). The `link` tag is best-effort: files
    downloaded before it existed get it appended on the next re-run.

---

## 5. Repository layout

```
musicdwn.py              # thin entry point (python musicdwn.py download <url>)
musicdwn/
  cli.py                 # typer app, summary lines, exit codes
  config.py              # TOML/env/CLI precedence
  normalize.py           # title/artist cleaning (unit-tested)
  downloader.py          # yt-dlp two-pass download + archive idempotency
  embed.py               # tag/sidecar writers, readback verification
  metadata.py            # track tags + cover art writers, backfill-safe
  providers/
    models.py            # Lyrics, LyricsType, TrackMatch
    base.py              # Provider base: throttle, retry, backoff
    parsing.py           # LRC / TTML / tlayered parsers
    subsonic.py jellyfin.py plex.py spotify.py
    ytmusic.py lrcred.py lrclib.py kugou.py netease.py
    __init__.py          # REGISTRY + find_lyrics (strict priority)
tests/                   # normalize, parsing, priority, metadata (pytest);
                         # test_e2e_tags.py opt-in via MUSICDWN_E2E=1
musicdwn.example.toml    # documented config template
musics/                  # default output (+ .musicdwn_archive.txt)
SPEC.md                  # this file
README.md                # quickstart
```

---

## 6. Setup, running and testing

Requires Python 3.11+ and `ffmpeg`/`ffprobe` on PATH. All commands run from
the repository root:

```bash
# One-time setup
python -m venv .venv
.venv/bin/pip install -r requirements.txt

# Run the app (CLI contract: §2.9)
.venv/bin/python musicdwn.py download <url> [options]

# Test suite (offline; all unit tests green = standing check, §3)
.venv/bin/python -m pytest tests/ -q

# Opt-in end-to-end test (real download; §3 standing checks)
MUSICDWN_E2E=1 .venv/bin/python -m pytest tests/test_e2e_tags.py
```

---
