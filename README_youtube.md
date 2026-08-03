# Lesson Search — searching your own YouTube playlists

Two ways to search the guitar tutorials you've saved:

| | What it is | Where it runs |
|---|---|---|
| `yt_lesson_search.py` | Terminal tool, stdlib-only (no `pip install`) | Desktop |
| **LESSONS** tab in `guitar_tools.html` | Same search, in the guitar app | Phone / browser |

Both work the same way: the YouTube Data API has **no endpoint that searches
inside your playlists**, so each one downloads your playlists into a local
index once, then searches that index offline. Searching costs no API quota and
works with no connection.

---

## 1. One-time Google setup

Both tools talk to YouTube as *you*, so you need your own OAuth client. It's
free and takes about five minutes.

1. Go to the [Google Cloud Console](https://console.cloud.google.com/) and
   create a project (any name).
2. **APIs & Services → Library →** search *YouTube Data API v3* → **Enable**.
3. **APIs & Services → OAuth consent screen**:
   - User type **External**, fill in the app name and your email.
   - Add the scope `.../auth/youtube.readonly`.
   - Under **Test users**, add your own Google address.
   - Leave it in **Testing** — you don't need Google to verify an app only you
     use. (Testing-mode refresh tokens expire after 7 days, so the CLI will
     occasionally ask you to sign in again. That's the only cost.)
4. **APIs & Services → Credentials → Create credentials → OAuth client ID.**
   Create one or both:

   - **For the CLI:** application type **Desktop app**. Download the JSON and
     save it as `~/.guitar-tools/client_secret.json`.
   - **For the web tab:** application type **Web application**. Under
     *Authorized JavaScript origins* add the origin you'll serve the page from,
     e.g. `http://localhost:8000`. Copy the client ID string.

---

## 2. The CLI

```bash
python3 yt_lesson_search.py auth     # opens a browser, once
python3 yt_lesson_search.py sync     # builds the index
python3 yt_lesson_search.py sweep picking
```

`sync` again whenever you've saved new videos. It only re-downloads playlists
whose video count changed, so repeat syncs are quick and cheap. Use
`sync --full` to force a complete rebuild (do this if you reordered or swapped
videos without changing a playlist's length).

```
search           yt_lesson_search.py <words>        (the word "search" is optional)
  --playlist/-p  only playlists matching this text
  --channel/-c   only this teacher/channel
  --limit/-n     max results (default 15)
  --sort         relevance (default) | date
  --open/-o N    open result N in your browser
  --json         machine-readable output

playlists        list what's in your index
sync             refresh the index   [--full] [--include-likes]
auth             sign in             [--logout]
```

Examples:

```bash
python3 yt_lesson_search.py "little wing"            # exact phrase
python3 yt_lesson_search.py bends -beginner          # exclude a word
python3 yt_lesson_search.py legato -c "Rhett Shull"  # one teacher
python3 yt_lesson_search.py pentatonic -p licks -o 1 # filter, then open the top hit
```

Files it writes, all mode-600 in `~/.guitar-tools/` (override with `GT_HOME`):

- `client_secret.json` — your OAuth client (you put this there)
- `yt_token.json` — your access/refresh tokens
- `yt_index.json` — the searchable index

`auth --logout` deletes the token and index. To also revoke access on Google's
side, visit [myaccount.google.com/permissions](https://myaccount.google.com/permissions).

---

## 3. The LESSONS tab

Google refuses OAuth from `file://`, so the page has to be served. From the
repo directory:

```bash
python3 -m http.server 8000
```

Then open <http://localhost:8000/guitar_tools.html> and:

1. **LESSONS → SETUP**, paste your **Web application** client ID, **SAVE**.
2. **SYNC PLAYLISTS** — sign in, wait for the index to build.
3. Search.

The index lives in that browser's `localStorage`; nothing is sent anywhere
except to Google's own API. If your library is too big for the ~5 MB storage
limit, descriptions get shortened automatically and you'll see a note saying
so. **SIGN OUT / CLEAR** wipes the local index and revokes the token.

To use it from your phone on the same network you'll need HTTPS (Google
requires it for non-localhost origins) — a tunnel like `ngrok`, `cloudflared`,
or hosting it on GitHub Pages all work; add whatever origin you end up with to
the client's *Authorized JavaScript origins*.

Sign-in only happens when you tap SYNC — Google's script isn't loaded
otherwise, so the tuner, chord detector, and metronome keep working with no
network at all.

---

## Search syntax (identical in both)

| You type | What it does |
|---|---|
| `sweep picking` | both words must appear somewhere |
| `"little wing"` | exact phrase |
| `bends -beginner` | exclude *beginner* |
| `-p licks` / playlist dropdown | restrict to one playlist |

Ranking prefers title matches over description matches, since the title is
what you actually remember about a lesson. Matches are accent- and
case-insensitive.

**Chapter deep links.** If a video's description has timestamps
(`3:45 Sweep picking basics`) and your query matches a chapter label, the
result links straight to that timestamp — that's the "find the bit of the
lesson I want" case, not just the video.

---

## Limits worth knowing

- **Only playlists you own.** The API's `mine=true` covers playlists on your
  account, public and private. Playlists you've *saved* from other channels
  aren't retrievable — Google exposes no endpoint for them.
- **Watch Later is not available** through the API at all, for anyone. Liked
  videos are: `sync --include-likes` on the CLI.
- Videos that have gone private or been deleted are skipped rather than
  indexed as "Private video".
- The API allows 10,000 quota units/day. A sync costs roughly one unit per
  50 videos, so you'd need a very large library to notice.
