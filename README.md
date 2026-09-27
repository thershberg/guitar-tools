# guitar-tools

- **`guitar_tools.html`** — single-file mobile web app: chromatic tuner, chord
  detector, metronome, and a **PLAYLISTS** tab running YouTube Playlist Search.
- **`youtube_playlist_search.py`** — the same search from the terminal.
  Stdlib only, no dependencies.

**YouTube Playlist Search** finds a saved tutorial by naming the song or the
artist, across the playlists you created *and* the ones you saved from other
channels. Needs a one-time Google OAuth setup — see
[YOUTUBE_PLAYLIST_SEARCH.md](YOUTUBE_PLAYLIST_SEARCH.md).

## On a phone

Served from GitHub Pages (Settings → Pages → deploy from `main`, root):

    https://thershberg.github.io/guitar-tools/

Add to Home Screen for a full-screen app. Playlist search needs
`https://thershberg.github.io` listed under *Authorized JavaScript origins* on
your Google OAuth client — see the setup doc.

## `/school-inbox` (Claude Code skill)

`.claude/skills/school-inbox/` — reads new email from the kids' schools, lists
the action points in each, adds calendar reminders, drafts replies, and (with
approval) sends them or fills in portal forms. Run `/school-inbox` in Claude
Code with the Gmail, Google Calendar and Google Drive connectors on.

Family details (schools, senders, kids, caregiver) are deliberately **not** in
this public repo: the skill reads them from a private Google Doc in your Drive
titled *School Inbox – Family Profile*.
