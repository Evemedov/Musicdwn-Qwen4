# musicdwn

Download music from **YouTube Music** via [yt-dlp](https://github.com/yt-dlp/yt-dlp)
and embed **synchronized lyrics** fetched from multiple lyrics providers.

- Single tracks, albums and playlists
- opus / m4a / mp3 output (ffmpeg conversion where needed)
- Strict lyrics-type priority: **word-synced → line-synced (LRC) → plain**
- Embedding into audio tags or sidecar `.lrc`/`.txt` files
- Full metadata: title/artist/album/date + embedded cover art + source link
- Idempotent downloads (yt-dlp download archive, `--force` to re-download)
- Exit codes: 0 = success, 1 = partial (some tracks without lyrics), 2 = error

## Requirements

- Python 3.11+
- `ffmpeg` (for m4a/mp3 conversion and opus remuxing)
- Optional: `deno` or `node` (recommended for current YouTube signature
  solving — auto-detected), `cookies.txt` for restricted YouTube content
- Optional: `ytmusicapi` (`pip install ytmusicapi`) to enable the `ytmusic` provider

## Installation

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Usage

```bash
.venv/bin/python musicdwn.py download <URL> [options]
```

`URL` is any YouTube / YouTube Music page (single track, album, playlist).

```bash
# Single track (opus by default)
.venv/bin/python musicdwn.py download "https://music.youtube.com/watch?v=lYBUbBu4W08"

# Album, m4a output into ~/Music
.venv/bin/python musicdwn.py download "https://music.youtube.com/playlist?list=PLAYLIST_ID" \
    --format m4a -o ~/Music

# Restrict / re-order providers, skip lyrics
.venv/bin/python musicdwn.py download <URL> --provider lrclib --provider netease
.venv/bin/python musicdwn.py download <URL> --no-lyrics
```

### Options

| Option | Description |
| --- | --- |
| `-o, --output DIR` | Output directory (default `musics/`) |
| `-T, --outtmpl TEMPLATE` | yt-dlp output template (default `%(artist)s/%(title)s.%(ext)s`) |
| `-f, --format {opus,m4a,mp3}` | Output format (default `opus`) |
| `--embed-mode {metadata,sidecar}` | Tags inside the file, or `.lrc`/`.txt` sidecars (default `metadata`) |
| `--cookies FILE` | Netscape cookies.txt for restricted content |
| `--provider NAME` | Provider order override (repeatable, in order) |
| `--duration-tolerance SECONDS` | Max duration deviation for a lyrics match (default `10`) |
| `--no-lyrics` | Skip the lyrics search |
| `--force` | Re-download even if the URL is in the archive |
| `--config FILE` | TOML config file (see `musicdwn.example.toml`) |
| `--log-level LEVEL` | `DEBUG`, `INFO`, `WARNING` or `ERROR` (default `WARNING`) |

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | success — every processed track got lyrics |
| `1` | partial success — some tracks downloaded but no lyrics were found |
| `2` | error — download/embed failures or invalid configuration |

## Configuration

Everything is optional — defaults work out of the box. Precedence:
CLI flags → environment variables → config file → defaults. Config file via
`--config` (see `musicdwn.example.toml`); relative paths resolve against the
config file's directory:

```toml
[general]
output_dir = "musics"
outtmpl = "%(artist)s/%(title)s.%(ext)s"
format = "opus"
embed_mode = "metadata"
duration_tolerance = 10

[providers]
# Default order (shown here; customize to re-rank providers):
order = ["subsonic", "jellyfin", "plex", "spotify", "ytmusic",
         "lrcred", "lrclib", "kugou", "netease"]

[subsonic]
url = "https://audio.example.org"
username = "user"
password = "secret"
```

The same settings work as environment variables: `MUSICDWN_OUTPUT_DIR`,
`MUSICDWN_OUTTMPL`, `MUSICDWN_FORMAT`, `MUSICDWN_COOKIES`,
`MUSICDWN_EMBED_MODE`, `MUSICDWN_PROVIDERS`, `MUSICDWN_DURATION_TOLERANCE`,
`MUSICDWN_LOG_LEVEL`; server credentials as `SUBSONIC_URL` / `SUBSONIC_USERNAME` /
`SUBSONIC_PASSWORD`, `JELLYFIN_URL` / `JELLYFIN_TOKEN`, `PLEX_URL` / `PLEX_TOKEN`.

## Providers

All providers are tried for word-synced lyrics first, then
line-synced, then plain — the first provider yielding that type wins.
Matches whose duration differs from the audio by more than
`--duration-tolerance` seconds are skipped (official vs. live version).

| Provider | Needs | Notes |
| --- | --- | --- |
| lrc.red | — | public; best word-synced coverage |
| lrclib | — | public |
| kugou | — | public; Chinese catalogue, occasionally unreachable |
| netease | — | public; some tracks region-blocked |
| ytmusic | `pip install ytmusicapi` | YouTube Music's own lyrics |
| subsonic | url + username + password | your Subsonic/FedoraGumbo server |
| jellyfin | url + token | your Jellyfin server |
| plex | url + token | experimental; expects a music library |
| spotify | — | experimental scraping; expected to break at times |

Word-synced lyrics are embedded as **enhanced LRC** (one timestamp per word);
after writing, the tag is read back and verified — a failed verification
exits non-zero.

## Metadata

Every downloaded file gets title/artist/album/date tags, embedded cover art,
and a `link` tag with the source YouTube Music page. Re-running `download`
on a known URL backfills a missing link without touching other tags.

## Tests

```bash
.venv/bin/python -m pytest tests/ -q
```

The end-to-end tag read-back test is network-gated; opt in with `MUSICDWN_E2E=1`.

---

*This script was written with the assistance of an AI coding agent.*
