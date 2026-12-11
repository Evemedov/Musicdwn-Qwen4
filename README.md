# musicdwn

Download music from **YouTube Music** via [yt-dlp](https://github.com/yt-dlp/yt-dlp)
and embed **synchronized lyrics** fetched from multiple lyrics providers
(lrc.red, lrclib, NetEase, Kugou, Subsonic, Jellyfin, Plex, Spotify, YouTube Music).

- Single tracks, albums and playlists
- opus / m4a / mp3 output (ffmpeg conversion where needed)
- Strict lyrics-type priority: **word-synced → line-synced (LRC) → plain**
- Embedding into audio tags (mutagen) or sidecar `.lrc`/`.txt` files
- Idempotent downloads (yt-dlp download archive, `--force` to re-download)
- Output paths/filenames via yt-dlp output templates (`%(artist)s/%(title)s.%(ext)s`)
- Fully console-based; exit codes distinguish success / partial success / error

## Requirements

- Python 3.11+
- `ffmpeg` (for m4a/mp3 conversion and opus remuxing)
- Optional: `deno` or `node` (recommended for current YouTube signature
  solving — musicdwn auto-detects them), `cookies.txt` for restricted YouTube
- Optional: `ytmusicapi` (`pip install ytmusicapi`) to enable the `ytmusic` provider

## Installation

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Usage

```bash
# Single track (default: opus, metadata embedding, musics/ output)
.venv/bin/python musicdwn.py download "https://music.youtube.com/watch?v=lYBUbBu4W08"

# mp3 output into a custom directory, sidecar lyrics, cookies, force re-download
.venv/bin/python musicdwn.py download <url> \
    --format mp3 --output ~/Music --embed-mode sidecar \
    --cookies cookies.txt --force

# Custom output template (yt-dlp syntax; artist subfolder)
.venv/bin/python musicdwn.py download <url> -T "%(artist)s/%(title)s.%(ext)s"

# Provider order override + verbose logging
.venv/bin/python musicdwn.py download <url> \
    --provider lrcred --provider lrclib --log-level INFO
```

### CLI options

| Flag | Meaning |
| --- | --- |
| `download <url>` | track/album/playlist URL |
| `-c, --config FILE` | TOML config file |
| `-o, --output DIR` | output directory (yt-dlp `paths.home`) |
| `-T, --outtmpl TMPL` | yt-dlp output template (`-o` syntax) |
| `-f, --format {opus,m4a,mp3}` | audio format |
| `--cookies FILE` | Netscape cookies.txt |
| `--embed-mode {metadata,sidecar}` | tag lyrics vs. `.lrc`/`.txt` sidecar |
| `--provider NAME` | override provider order (repeatable) |
| `--duration-tolerance S` | duration mismatch tolerance (default 10 s) |
| `--force` | re-download despite the download archive |
| `--no-lyrics` | download only |
| `--log-level LEVEL` | DEBUG/INFO/WARNING/ERROR (default WARNING) |

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | success — every processed track got lyrics |
| `1` | partial success — some tracks downloaded but no lyrics were found |
| `2` | error — download/embed failures or invalid configuration |

## Configuration

Copy `musicdwn.example.toml` to `musicdwn.toml`. Precedence:
**CLI flags > environment variables > config file > defaults.**

Environment variables: `MUSICDWN_OUTPUT_DIR`, `MUSICDWN_OUTTMPL`,
`MUSICDWN_FORMAT`, `MUSICDWN_COOKIES`, `MUSICDWN_EMBED_MODE`,
`MUSICDWN_PROVIDERS` (comma-separated), `MUSICDWN_LOG_LEVEL`,
`MUSICDWN_DURATION_TOLERANCE`, plus provider credentials
`SUBSONIC_URL/USERNAME/PASSWORD`, `JELLYFIN_URL/TOKEN`, `PLEX_URL/TOKEN`.
No secrets are hardcoded anywhere.

## Providers

Each provider is an isolated module with a shared interface
(`search(...) -> list[TrackMatch]`, `fetch_lyrics(match) -> Lyrics | None`),
mandatory timeouts, retries with exponential backoff and rate limiting.
Broken/unavailable providers are logged and skipped — they never crash the run.

| Provider | Type | Notes |
| --- | --- | --- |
| `subsonic` | plain | `getLyrics` API, Basic Auth / u+p params |
| `jellyfin` | plain/LRC | REST API, `X-Emby-Token` |
| `plex` | experimental | REST API, `X-Plex-Token`; no official lyrics endpoint — degrades gracefully |
| `spotify` | experimental | open.spotify.com scraping; expected to break, isolated module |
| `ytmusic` | plain/LRC | via optional `ytmusicapi` |
| `lrcred` | **word-synced**/LRC | https://lrc.red/api TTML; custom contact User-Agent |
| `lrclib` | LRC/plain | v2 API: search then fetch |
| `kugou` | LRC | metadata-based search; endpoints rotate often |
| `netease` | **word-synced**/LRC | `tlayered` karaoke data; search API may be blocked |

### Search semantics

For each track, providers are queried with **cleaned** title/artist
(decorations like `(OFFICIAL VIDEO)` stripped, `feat.` artists moved to the
artist field, `Artist - Title` splits handled, `VEVO` suffixes removed —
raw values are kept for filenames and logging).

Types are sought strictly: **word-synced** across all providers first, then
**line-synced**, then **plain**. The first provider yielding the sought type
wins; types are never mixed across providers. Candidates are disambiguated by
duration within a configurable tolerance (default 10 s).

## Embedding

- **metadata** (default): opus → Vorbis comments (`LYRICS` / `SYNCEDLYRICS` /
  custom `LYRICS_WORD`), mp3 → ID3 `USLT` / `TXXX`, m4a → `----:com.apple.iTunes:*`
  freeform atoms via mutagen. Word-synced lyrics are stored as *enhanced LRC*
  (valid LRC with nested `<mm:ss.xx>` word timestamps). Every write is
  validated by reading the tags back and running ffprobe.
- **sidecar**: `.lrc` (synced/word) or `.txt` (plain) next to the audio file,
  tags untouched.

## Tests

```bash
.venv/bin/python -m pytest tests/ -v
```

Covers title/artist normalization, lyrics format parsing (LRC, TTML,
netease tlayered, enhanced-LRC rendering) and the provider priority logic.
