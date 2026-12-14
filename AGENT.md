# AGENT.md — working agreements for this repo

**Keep the instructions in this file short.** Add only agreements that are
actually needed; trim when in doubt.

## Git

1. **Git is maintained by the user.** Never commit, push, or rewrite history
   unless the user explicitly asks for it. The user writes their own commit
   messages.
2. **Never commit secrets or user data.** `cookies.txt`, `musicdwn.toml` and
   `musics/` are gitignored — keep it that way; don't stage around the
   ignore rules.

## Documentation

3. **Common updates of the script's behavior must be described in `SPEC.md`.**
   SPEC.md is the agreed contract; if a change alters what the app does or how
   "done" is defined, update it in the same change.
4. **Documentation must match reality.** Before writing or changing docs,
   verify claims against the actual code/CLI (flags, defaults, env var names
   have drifted before).

## Tests

5. **Common additions of functionality must be covered by tests.**
6. **Editing existing tests is restricted — ask the user first.** Adding new
   test files/cases for new features is expected; changing what existing
   tests assert requires the user's approval.

## Collaboration

7. **If there is a better way to do something than the user wrote, ask about it** 
   before switching approaches — don't silently replace the user's design.
8. **Explicit scope instructions win.** If the user says e.g. "no test or
   .md changes for this bug", follow exactly that scope, even if it conflicts
   with the general rules above.

## Other agreements learned in practice

- **`musics/` is the user's real library.** Check its current state before
  re-downloading or repairing files (files may have been deleted/moved
  between sessions); verify any write by reading the tags back.
- **One `LYRICS` tag for all lyric types** (user's decision): content
  distinguishes the type (enhanced LRC / LRC / plain). Legacy
  `SYNCEDLYRICS`/`LYRICS_WORD` tags are still recognized on read and removed
  on re-embed — don't reintroduce separate tags.
- **ffmpeg writes `encoder`/`language` tags into fresh files** — preserve
  them when post-processing.
- Use `/tmp/opencode` for scratch files.
