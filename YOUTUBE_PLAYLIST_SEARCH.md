# YouTube Playlist Search

Find the tutorial you saved by naming the **song or the artist** — or part of
either. Two front ends, same search:

| | What it is | Where it runs |
|---|---|---|
| `youtube_playlist_search.py` | Terminal tool, stdlib-only (no `pip install`) | Desktop |
| **PLAYLISTS** tab in `guitar_tools.html` | Same search inside the guitar app | Phone / browser |

The YouTube Data API has **no endpoint that searches inside playlists**, so
both tools download your playlists into a local index once, then search that
index offline. Searching is instant, costs no API quota, and works with no
connection.

---

## 1. Which playlists it can reach

| | Reachable? | How |
|---|---|---|
| Playlists **you created** (public *and* private) | Yes | automatic |
| Playlists you **saved from someone else** | Yes | name them once — `add <url>`, or the SETUP box in the app |
| Your **Liked videos** | Yes | `sync --include-likes` |
| **Watch Later** | No | Google blocks it for every app, including this one |
| Auto-generated **mixes** (`RD…` links) | No | not readable through the API |

Saved playlists need naming because YouTube's "my playlists" call only ever
returns playlists on your own account — there is no API for the ones you've
saved to your library. Paste the link once and every later sync picks it up.

---

## 2. One-time Google setup

Both tools talk to YouTube as *you*, so you need your own OAuth client. Free,
about five minutes.

1. In the [Google Cloud Console](https://console.cloud.google.com/), create a
   project (any name).
2. **APIs & Services → Library →** *YouTube Data API v3* → **Enable**.
3. **APIs & Services → OAuth consent screen**:
   - User type **External**; fill in an app name and your email.
   - Add the scope `.../auth/youtube.readonly`.
   - Under **Test users**, add your own Google address.
   - Leave it in **Testing** — Google doesn't need to verify an app only you
     use. (Testing-mode refresh tokens expire after 7 days, so the CLI will
     occasionally ask you to sign in again. That's the only cost.)
4. **APIs & Services → Credentials → Create credentials → OAuth client ID**,
   then create one or both:
   - **For the CLI:** type **Desktop app**. Download the JSON to
     `~/.guitar-tools/client_secret.json`.
   - **For the app tab:** type **Web application**. Add the origin you'll serve
     the page from (e.g. `http://localhost:8000`) under *Authorized JavaScript
     origins*, and copy the client ID.

---

## 3. The CLI

```bash
python3 youtube_playlist_search.py auth          # opens a browser, once
python3 youtube_playlist_search.py add https://www.youtube.com/playlist?list=PL…
python3 youtube_playlist_search.py sync          # build the index
python3 youtube_playlist_search.py little wing
```

Re-`sync` whenever you've saved new videos. It only re-downloads playlists
whose video count changed, so repeat syncs are quick. `sync --full` forces a
complete rebuild — use it if you reordered or swapped videos without changing a
playlist's length, or after `remove`.

```
search      youtube_playlist_search.py <words>     ("search" is optional)
  -p/--playlist   only playlists matching this text
  -c/--channel    only this teacher's channel
  -n/--limit      max results (default 15)
  -o/--open N     open result N in your browser
  --sort          relevance (default) | date
  --json          machine-readable output

add         index a saved playlist, by URL or ID
remove      stop indexing one
playlists   list what's indexed, and where each came from
sync        refresh the index    [--full] [--include-likes]
auth        sign in              [--logout]
```

Examples:

```bash
python3 youtube_playlist_search.py hendrix                 # every Hendrix lesson
python3 youtube_playlist_search.py "stairway to heaven"    # exact phrase
python3 youtube_playlist_search.py wing -c "Marty Music"   # one teacher
python3 youtube_playlist_search.py blackbird -o 1          # open the top hit
```

Files it writes, all mode-600, in `~/.guitar-tools/` (override with `GT_HOME`):

| File | What |
|---|---|
| `client_secret.json` | your OAuth client (you put this there) |
| `yt_token.json` | access + refresh tokens |
| `saved_playlists.json` | the saved playlists you added |
| `yt_index.json` | the searchable index |

`auth --logout` deletes the token and index. To revoke access on Google's side
too, visit [myaccount.google.com/permissions](https://myaccount.google.com/permissions).

---

## 4. The PLAYLISTS tab (on a computer)

Google refuses OAuth from `file://`, so the page has to be served:

```bash
python3 -m http.server 8000
```

Open <http://localhost:8000/guitar_tools.html>, then:

1. **PLAYLISTS → SETUP** — paste your **Web application** client ID, **SAVE**.
2. Paste any saved-playlist links into the second box, **SAVE PLAYLISTS**.
3. **SYNC PLAYLISTS** — sign in, wait for the index to build.
4. Search.

The index lives in that browser's `localStorage`; nothing goes anywhere except
to Google's own API. If your library exceeds the ~5 MB storage limit,
descriptions are shortened automatically and the status line says so.
**SIGN OUT / CLEAR** wipes the local index and revokes the token.

Sign-in only happens when you tap SYNC — Google's script isn't loaded
otherwise, so the tuner, chord detector, and metronome keep working with no
network at all.

---

## 5. On your phone

Google only allows OAuth from `localhost` or **HTTPS**, so the page has to be
hosted. This repo is public and already has GitHub Pages available, which makes
it a two-toggle job:

1. **Get the code onto the branch Pages serves.** Pages publishes one branch —
   normally `main` — so merge the feature branch first.
2. **Settings → Pages** → *Source: Deploy from a branch* → **main** / **/ (root)**
   → Save. A minute later the app is at:

   ```
   https://thershberg.github.io/guitar-tools/
   ```

   (`index.html` redirects to `guitar_tools.html`, so the short URL is enough.)
3. **Authorise the origin.** In the Google Cloud Console, open your **Web
   application** OAuth client and add to *Authorized JavaScript origins*:

   ```
   https://thershberg.github.io
   ```

   Origin only — no path, no trailing slash. Sign-in fails with
   `redirect_uri_mismatch` / `origin mismatch` until this is saved, and Google
   can take a few minutes to apply it.
4. On the phone, open the URL, go to **PLAYLISTS → SETUP**, paste the same
   client ID, add any saved-playlist links, and **SYNC PLAYLISTS**. The index is
   per-browser, so this sync is separate from the one on your desktop.

**Add to Home Screen** (Share → Add to Home Screen on iOS, ⋮ → Install on
Android) gives it an icon and launches it full-screen with no browser chrome —
`manifest.webmanifest` and `icons/` exist for that.

Two things worth knowing about phone storage: iOS Safari clears `localStorage`
for sites you haven't opened in about a week, and the index is per-browser
anyway — if search comes up empty, tap SYNC again. Your client ID survives
separately, so it's one tap.

Anything that serves HTTPS works equally well if you'd rather not use Pages —
`cloudflared tunnel`, `ngrok`, Netlify — just add whichever origin you end up
with in step 3.

---

## 6. How searching works

| You type | What it does |
|---|---|
| `little wing` | both words must appear somewhere |
| `hendrix` | matches the artist inside titles |
| `"stairway to heaven"` | exact phrase |
| `bends -beginner` | exclude *beginner* |
| `-p licks` / the dropdown | restrict to one playlist |

Case- and accent-insensitive throughout, and every match is a partial match —
`hendrix` finds *Jimi Hendrix*, `wing` finds *Little Wing*.

**Ranking is built around song and artist names.** A tutorial title is mostly
boilerplate, so the tool indexes a boilerplate-free version of each title and
weights it above everything else:

```
How to Play Little Wing by Jimi Hendrix | Guitar Lesson with TAB
    ->  little wing jimi hendrix
```

So naming a song or artist beats an incidental mention elsewhere: searching
`little` puts the *Little Wing* lessons above *"10 Guitar Lessons Every
Beginner Needs (Little Tips)"*. Words dropped from that field (*guitar*,
*lesson*, *tutorial*, *tab*, *cover*, *how to play*…) are still searchable —
they just no longer decide the ordering. Anything you'd plausibly search for on
purpose (*solo*, *intro*, *chords*, *acoustic*, *fingerstyle*) is kept.

**Chapter deep links.** If a description has timestamps
(`3:45 Sweep picking basics`) and your query matches a chapter label, the
result links straight to that timestamp — landing on the part of the lesson you
searched for, not the start of a 40-minute video.

---

## Limits worth knowing

- Videos that went private or were deleted are skipped, not indexed as
  "Private video".
- Incremental sync detects changes by a playlist's video count. Swap a video
  without changing the count and it won't notice — `sync --full` fixes it.
- The API allows 10,000 quota units/day; a sync costs about one unit per 50
  videos, so even a very large library is a rounding error.
