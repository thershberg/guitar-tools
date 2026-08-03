#!/usr/bin/env python3
"""YouTube Playlist Search — find the lesson you saved, by song or artist.

The YouTube Data API has no "search inside my playlists" endpoint, so this
tool pulls your playlists into a local index (`sync`) and searches that index
offline (`search`). Searching costs no API quota and works on a plane.

Playlists you created are found automatically; playlists you saved from other
channels have to be named once with `add <url>` — the API offers no way to
list them.

Stdlib only — no pip install required.

Quick start:
    python3 youtube_playlist_search.py auth      # one-time Google sign-in
    python3 youtube_playlist_search.py sync      # build the local index
    python3 youtube_playlist_search.py little wing
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.server
import json
import os
import re
import secrets
import shutil
import sys
import textwrap
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timezone

# ─── Config ───────────────────────────────────────────────────────────────────

HOME = os.path.expanduser(os.environ.get("GT_HOME", "~/.guitar-tools"))
TOKEN_PATH = os.path.join(HOME, "yt_token.json")
INDEX_PATH = os.path.join(HOME, "yt_index.json")
CLIENT_PATH = os.path.join(HOME, "client_secret.json")
SAVED_PATH = os.path.join(HOME, "saved_playlists.json")

AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"
API_BASE = "https://www.googleapis.com/youtube/v3"
SCOPE = "https://www.googleapis.com/auth/youtube.readonly"

# Field weights for ranking. A tutorial title is mostly boilerplate, so the
# song/artist part of it (see song_artist) outranks the raw title; descriptions
# are the noisiest of all (links, gear lists, socials).
W_SONG = 9.0
W_TITLE = 6.0
W_CHAPTER = 4.0
W_CHANNEL = 2.0
W_PLAYLIST = 1.5
W_DESC = 1.0

INDEX_VERSION = 3
DESC_LIMIT = 4000  # chars of description kept per video

# Words that appear in tutorial titles regardless of which song it is. Stripping
# them leaves the song and artist, so "little wing" scores against
# "little wing jimi hendrix" instead of competing with "guitar lesson tab".
# Deliberately conservative: anything a search might legitimately name (solo,
# intro, chords, acoustic, fingerstyle…) stays, and every word here is still
# searchable via the full title field.
NOISE_WORDS = {
    "play", "plays", "playing", "played", "learn", "learning", "guitar",
    "guitars", "lesson", "lessons", "tutorial", "tutorials", "tab", "tabs",
    "tabbed", "tablature", "cover", "by", "w", "with", "hd", "hq", "4k",
    "official", "video", "ft", "feat", "featuring", "part", "pt", "episode",
    "ep", "free", "online", "watch", "guide",
}

# Stripped as phrases, before single words, so 'Stairway To Heaven' keeps its
# 'to' while 'How To Play …' loses the whole opener.
NOISE_PHRASES = re.compile(
    r"\b(?:how\s+to\s+play|learn(?:ing)?\s+to\s+play|how\s+to)\b", re.I
)

# Placeholder titles YouTube returns for videos that went away.
DEAD_TITLES = {"private video", "deleted video", "[private video]", "[deleted video]"}


# ─── Small helpers ────────────────────────────────────────────────────────────


def die(msg: str, code: int = 1) -> "NoReturn":  # type: ignore[valid-type]
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(code)


def ensure_home() -> None:
    os.makedirs(HOME, mode=0o700, exist_ok=True)


def write_private_json(path: str, data: dict) -> None:
    ensure_home()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def read_json(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


class Colors:
    """ANSI codes, blanked out when stdout isn't a terminal."""

    def __init__(self, enabled: bool):
        self.bold = "\033[1m" if enabled else ""
        self.dim = "\033[2m" if enabled else ""
        self.green = "\033[32m" if enabled else ""
        self.cyan = "\033[36m" if enabled else ""
        self.yellow = "\033[33m" if enabled else ""
        self.reset = "\033[0m" if enabled else ""
        self.hit = "\033[1;33m" if enabled else ""


BRACKETS_RE = re.compile(r"[\(\[\{][^)\]\}]*[\)\]\}]")
SEGMENT_RE = re.compile(r"\s*[|•·:]\s*|\s+[-–—]\s+")
WORD_RE = re.compile(r"[a-z0-9']+")


def song_artist(title: str) -> str:
    """Reduce a tutorial title to the song and artist words inside it.

    'How to Play Little Wing by Jimi Hendrix | Guitar Lesson w/ TAB'
        -> 'little wing jimi hendrix'

    Returns folded text — this is a search field, never displayed. Falls back to
    the whole folded title when a title is nothing but boilerplate.
    """

    def keep_bracket(match: re.Match) -> str:
        inner = match.group(0)[1:-1]
        words = WORD_RE.findall(fold(inner))
        # '(Oasis)' is the artist; '(Guitar Lesson)' is noise.
        return "" if words and all(w in NOISE_WORDS for w in words) else " " + inner + " "

    stripped = NOISE_PHRASES.sub(" ", BRACKETS_RE.sub(keep_bracket, title))

    kept = []
    for segment in SEGMENT_RE.split(stripped):
        words = WORD_RE.findall(fold(segment))
        if words and all(w in NOISE_WORDS for w in words):
            continue  # a whole '| Guitar Lesson' style segment
        kept.append(segment)

    meat = " ".join(kept) if kept else stripped
    words = [w for w in WORD_RE.findall(fold(meat)) if w not in NOISE_WORDS]
    return " ".join(words) if words else fold(title)


def fold(text: str) -> str:
    """Lowercase and strip accents so 'Vai' matches 'Vaí' and vice versa."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


# ─── OAuth (installed-app flow with PKCE) ─────────────────────────────────────


def load_client_config() -> tuple[str, str]:
    """Return (client_id, client_secret) from env or the downloaded JSON."""
    env_id = os.environ.get("GT_YT_CLIENT_ID")
    env_secret = os.environ.get("GT_YT_CLIENT_SECRET")
    if env_id:
        return env_id, env_secret or ""

    raw = read_json(CLIENT_PATH)
    if not raw:
        die(
            f"no OAuth client found.\n"
            f"  Create a Desktop-app OAuth client in Google Cloud Console (YouTube\n"
            f"  Data API v3 enabled), download the JSON, and save it to:\n"
            f"    {CLIENT_PATH}\n"
            f"  Or set GT_YT_CLIENT_ID / GT_YT_CLIENT_SECRET. See YOUTUBE_PLAYLIST_SEARCH.md."
        )
    block = raw.get("installed") or raw.get("web") or raw
    cid = block.get("client_id")
    if not cid:
        die(f"{CLIENT_PATH} has no client_id — is it the file you downloaded?")
    return cid, block.get("client_secret", "")


class _RedirectHandler(http.server.BaseHTTPRequestHandler):
    """Catches the single browser redirect Google sends back."""

    result: dict = {}

    def do_GET(self) -> None:  # noqa: N802
        query = urllib.parse.urlparse(self.path).query
        _RedirectHandler.result = {
            k: v[0] for k, v in urllib.parse.parse_qs(query).items()
        }
        ok = "code" in _RedirectHandler.result
        body = (
            "<html><body style='font-family:Helvetica,Arial;background:#0d1f2d;"
            "color:#e6edf3;text-align:center;padding-top:80px'>"
            f"<h2 style='color:{'#4ade80' if ok else '#f87171'}'>"
            f"{'Signed in 🎸' if ok else 'Sign-in failed'}</h2>"
            "<p>You can close this tab and go back to the terminal.</p>"
            "</body></html>"
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *_args) -> None:  # silence the default logging
        pass


def post_form(url: str, fields: dict) -> dict:
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/x-www-form-urlencoded"}
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        try:
            parsed = json.loads(detail)
            detail = parsed.get("error_description") or parsed.get("error") or detail
        except json.JSONDecodeError:
            pass
        die(f"token request failed ({exc.code}): {detail}")


def do_auth_flow() -> dict:
    """Run the browser consent flow and persist the resulting tokens."""
    client_id, client_secret = load_client_config()

    verifier = secrets.token_urlsafe(64)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    state = secrets.token_urlsafe(16)

    server = http.server.HTTPServer(("127.0.0.1", 0), _RedirectHandler)
    redirect_uri = f"http://127.0.0.1:{server.server_port}/"

    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPE,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "access_type": "offline",
        "prompt": "consent",
    }
    url = AUTH_URI + "?" + urllib.parse.urlencode(params)

    print("Opening your browser to sign in to Google…")
    print(f"If nothing opens, paste this URL:\n\n{url}\n")
    try:
        webbrowser.open(url)
    except Exception:  # headless box, no browser — the printed URL still works
        pass

    server.timeout = 300
    server.handle_request()
    result = _RedirectHandler.result
    server.server_close()

    if not result:
        die("timed out waiting for the browser redirect.")
    if result.get("state") != state:
        die("state mismatch on the OAuth redirect — aborting.")
    if "error" in result:
        die(f"Google returned: {result['error']}")

    payload = {
        "client_id": client_id,
        "code": result["code"],
        "code_verifier": verifier,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
    }
    if client_secret:
        payload["client_secret"] = client_secret

    tok = post_form(TOKEN_URI, payload)
    if "refresh_token" not in tok:
        die(
            "Google did not return a refresh token. Revoke this app's access at\n"
            "  https://myaccount.google.com/permissions\n"
            "and run `auth` again."
        )
    saved = {
        "access_token": tok["access_token"],
        "refresh_token": tok["refresh_token"],
        "expires_at": time.time() + int(tok.get("expires_in", 3600)) - 60,
    }
    write_private_json(TOKEN_PATH, saved)
    print(f"Signed in. Token saved to {TOKEN_PATH} (mode 600).")
    return saved


def get_access_token(interactive: bool = True) -> str:
    tok = read_json(TOKEN_PATH)
    if not tok:
        if not interactive:
            die("not signed in — run `auth` first.")
        tok = do_auth_flow()

    if tok.get("expires_at", 0) > time.time():
        return tok["access_token"]

    client_id, client_secret = load_client_config()
    payload = {
        "client_id": client_id,
        "refresh_token": tok["refresh_token"],
        "grant_type": "refresh_token",
    }
    if client_secret:
        payload["client_secret"] = client_secret
    fresh = post_form(TOKEN_URI, payload)

    tok["access_token"] = fresh["access_token"]
    tok["expires_at"] = time.time() + int(fresh.get("expires_in", 3600)) - 60
    if "refresh_token" in fresh:
        tok["refresh_token"] = fresh["refresh_token"]
    write_private_json(TOKEN_PATH, tok)
    return tok["access_token"]


# ─── YouTube API ──────────────────────────────────────────────────────────────


def api_get(path: str, params: dict, token: str) -> dict:
    url = f"{API_BASE}/{path}?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})

    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode(errors="replace")
            reason = ""
            try:
                errs = json.loads(body).get("error", {})
                reason = (errs.get("errors") or [{}])[0].get("reason", "")
                message = errs.get("message", body)
            except json.JSONDecodeError:
                message = body

            if reason == "quotaExceeded":
                die(
                    "YouTube API daily quota exceeded. It resets at midnight "
                    "Pacific.\nYour existing index still works for `search`."
                )
            if exc.code in (500, 503) or reason in ("rateLimitExceeded", "backendError"):
                if attempt < 3:
                    time.sleep(2**attempt)
                    continue
            die(f"API {path} failed ({exc.code}): {message}")
        except urllib.error.URLError as exc:
            if attempt < 3:
                time.sleep(2**attempt)
                continue
            die(f"network error talking to YouTube: {exc.reason}")
    return {}


def paginate(path: str, params: dict, token: str):
    page = None
    while True:
        call = dict(params)
        if page:
            call["pageToken"] = page
        data = api_get(path, call, token)
        yield from data.get("items", [])
        page = data.get("nextPageToken")
        if not page:
            return


def fetch_playlists(token: str, include_likes: bool) -> list[dict]:
    out = []
    for item in paginate(
        "playlists",
        {"part": "snippet,contentDetails,status", "mine": "true", "maxResults": 50},
        token,
    ):
        snip = item["snippet"]
        out.append(
            {
                "id": item["id"],
                "title": snip["title"],
                "description": snip.get("description", ""),
                "itemCount": item.get("contentDetails", {}).get("itemCount", 0),
                "privacy": item.get("status", {}).get("privacyStatus", "unknown"),
            }
        )

    if include_likes:
        channels = api_get(
            "channels", {"part": "contentDetails", "mine": "true"}, token
        ).get("items", [])
        for ch in channels:
            likes = (
                ch.get("contentDetails", {}).get("relatedPlaylists", {}).get("likes")
            )
            if likes:
                out.append(
                    {
                        "id": likes,
                        "title": "Liked videos",
                        "description": "",
                        "itemCount": -1,  # unknown; always re-synced
                        "privacy": "private",
                    }
                )
    return out


def fetch_playlists_by_id(ids: list[str], token: str) -> list[dict]:
    """Metadata for playlists you don't own (saved from other channels).

    `mine=true` only ever returns playlists on your own account, so saved ones
    have to be named explicitly — that's what `add` is for.
    """
    out, missing = [], set(ids)
    for start in range(0, len(ids), 50):
        batch = ids[start : start + 50]
        for item in api_get(
            "playlists",
            {"part": "snippet,contentDetails,status", "id": ",".join(batch),
             "maxResults": 50},
            token,
        ).get("items", []):
            missing.discard(item["id"])
            snip = item["snippet"]
            out.append(
                {
                    "id": item["id"],
                    "title": snip["title"],
                    "description": snip.get("description", ""),
                    "itemCount": item.get("contentDetails", {}).get("itemCount", 0),
                    "privacy": item.get("status", {}).get("privacyStatus", "unknown"),
                    "channel": snip.get("channelTitle", ""),
                    "saved": True,
                }
            )
    for pid in missing:
        print(
            f"  ! {pid} is unavailable — private, deleted, or an auto-generated "
            f"mix (RD…), which the API can't read.",
            file=sys.stderr,
        )
    return out


def load_saved_ids() -> list[str]:
    return (read_json(SAVED_PATH) or {}).get("ids", [])


def save_saved_ids(ids: list[str]) -> None:
    write_private_json(SAVED_PATH, {"ids": ids})


PLAYLIST_ID_RE = re.compile(r"[?&]list=([A-Za-z0-9_-]+)")


def parse_playlist_id(text: str) -> str | None:
    """Accept a full URL, a `list=` param, or a bare playlist ID."""
    text = text.strip()
    match = PLAYLIST_ID_RE.search(text)
    if match:
        return match.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{12,}", text) and not text.startswith("http"):
        return text
    return None


def cmd_add(args: argparse.Namespace) -> None:
    ids = load_saved_ids()
    added = []
    for raw in args.playlist:
        pid = parse_playlist_id(raw)
        if not pid:
            print(f"skipped {raw!r} — not a playlist URL or ID", file=sys.stderr)
            continue
        if pid.startswith("RD"):
            print(f"skipped {pid} — auto-generated mixes aren't readable via the API",
                  file=sys.stderr)
            continue
        if pid in ids:
            print(f"already added: {pid}")
            continue
        ids.append(pid)
        added.append(pid)

    save_saved_ids(ids)
    if added:
        print(f"Added {len(added)} playlist(s). Run `sync` to index them.")


def cmd_remove(args: argparse.Namespace) -> None:
    ids = load_saved_ids()
    gone = []
    for raw in args.playlist:
        pid = parse_playlist_id(raw) or raw
        if pid in ids:
            ids.remove(pid)
            gone.append(pid)
    save_saved_ids(ids)
    print(f"Removed {len(gone)} playlist(s)." if gone else "Nothing matched.")
    if gone:
        print("Run `sync --full` to drop their videos from the index.")


def fetch_items(playlist_id: str, token: str) -> list[dict]:
    out = []
    for item in paginate(
        "playlistItems",
        {"part": "snippet,contentDetails", "playlistId": playlist_id, "maxResults": 50},
        token,
    ):
        snip = item["snippet"]
        vid = snip.get("resourceId", {}).get("videoId")
        if not vid:
            continue  # a non-video entry, rare but possible
        title = snip.get("title", "")
        if title.strip().lower() in DEAD_TITLES:
            continue
        out.append(
            {
                "videoId": vid,
                "title": title,
                "description": snip.get("description", "")[:DESC_LIMIT],
                "channel": snip.get("videoOwnerChannelTitle", ""),
                "addedAt": snip.get("publishedAt", ""),
                "publishedAt": item.get("contentDetails", {}).get("videoPublishedAt", ""),
            }
        )
    return out


# ─── Index ────────────────────────────────────────────────────────────────────


def load_index(required: bool = True) -> dict:
    idx = read_json(INDEX_PATH)
    if not idx:
        if required:
            die("no index yet — run `sync` first.")
        return {"version": INDEX_VERSION, "playlists": {}, "videos": {}}
    if idx.get("version") != INDEX_VERSION:
        die("index was built by an older version — run `sync --full` to rebuild.")
    return idx


def cmd_sync(args: argparse.Namespace) -> None:
    token = get_access_token()
    old = load_index(required=False)
    old_videos: dict = old.get("videos", {}) if not args.full else {}
    old_playlists: dict = old.get("playlists", {}) if not args.full else {}

    print("Fetching playlists…")
    playlists = fetch_playlists(token, args.include_likes)

    saved_ids = load_saved_ids()
    if saved_ids:
        playlists += fetch_playlists_by_id(saved_ids, token)
    if not playlists:
        die("no playlists found. Add saved ones with `add <playlist url>`.")

    videos: dict[str, dict] = {}
    pl_meta: dict[str, dict] = {}
    reused = 0

    for pl in playlists:
        pid, count = pl["id"], pl["itemCount"]
        prev = old_playlists.get(pid)
        unchanged = (
            prev is not None
            and count >= 0
            and prev.get("itemCount") == count
            and not args.full
        )

        if unchanged:
            items = [
                {
                    "videoId": vid_id,
                    "title": vid["title"],
                    "description": vid.get("description", ""),
                    "channel": vid.get("channel", ""),
                    "publishedAt": vid.get("publishedAt", ""),
                    "songArtist": vid.get("songArtist") or song_artist(vid["title"]),
                    "addedAt": vid["playlists"][pid],
                }
                for vid_id, vid in old_videos.items()
                if pid in vid.get("playlists", {})
            ]
            reused += 1
            print(f"  ↺ {pl['title']} ({len(items)} cached)")
        else:
            items = fetch_items(pid, token)
            print(f"  ↓ {pl['title']} ({len(items)})")

        pl_meta[pid] = {
            "title": pl["title"],
            "itemCount": len(items) if count < 0 else count,
            "privacy": pl["privacy"],
            "saved": pl.get("saved", False),
            "channel": pl.get("channel", ""),
        }

        for it in items:
            if "songArtist" not in it:
                it["songArtist"] = song_artist(it["title"])
            vid = videos.setdefault(
                it["videoId"],
                {
                    "title": it["title"],
                    "description": it["description"],
                    "channel": it["channel"],
                    "publishedAt": it["publishedAt"],
                    "songArtist": song_artist(it["title"]),
                    "playlists": {},
                },
            )
            vid["playlists"][pid] = it.get("addedAt", "")

    index = {
        "version": INDEX_VERSION,
        "syncedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "playlists": pl_meta,
        "videos": videos,
    }
    write_private_json(INDEX_PATH, index)

    note = f" ({reused} unchanged, served from cache)" if reused else ""
    print(
        f"\nIndexed {len(videos)} videos across {len(pl_meta)} playlists{note}."
        f"\nSaved to {INDEX_PATH}"
    )


# ─── Query parsing & scoring ──────────────────────────────────────────────────

TIMESTAMP_RE = re.compile(
    r"^\s*\(?\[?(\d{1,2}:\d{2}(?::\d{2})?)\]?\)?\s*[-–—:.)\]]*\s*(\S.*?)\s*$"
)


def parse_query(words: list[str]) -> tuple[list[str], list[str]]:
    """Split a query into (required terms, excluded terms).

    Supports "quoted phrases" and -excluded terms.
    """
    raw = " ".join(words)
    terms, excluded = [], []
    for match in re.finditer(r'([-!]?)"([^"]+)"|([-!]?)(\S+)', raw):
        neg = match.group(1) or match.group(3)
        text = match.group(2) or match.group(4) or ""
        text = fold(text.strip())
        if not text:
            continue
        (excluded if neg else terms).append(text)
    return terms, excluded


def parse_chapters(description: str) -> list[tuple[int, str]]:
    """Pull '3:45 Sweep picking' style chapter lines out of a description."""
    chapters = []
    for line in description.splitlines():
        m = TIMESTAMP_RE.match(line)
        if not m:
            continue
        parts = [int(p) for p in m.group(1).split(":")]
        seconds = 0
        for p in parts:
            seconds = seconds * 60 + p
        label = m.group(2).strip(" -–—:|")
        if label:
            chapters.append((seconds, label))
    return chapters


def term_score(term: str, haystack: str, weight: float) -> float:
    """Score one term against one field. Whole-word hits beat substring hits."""
    if not haystack:
        return 0.0
    hits = haystack.count(term)
    if not hits:
        return 0.0
    score = weight * min(hits, 3) / 3.0
    if re.search(rf"(?<!\w){re.escape(term)}(?!\w)", haystack):
        score += weight * 0.5
    return score


def search_index(
    index: dict,
    terms: list[str],
    excluded: list[str],
    playlist_filter: str | None,
    channel_filter: str | None,
) -> list[dict]:
    playlists = index["playlists"]
    pl_filter = fold(playlist_filter) if playlist_filter else None
    ch_filter = fold(channel_filter) if channel_filter else None
    results = []

    for vid_id, vid in index["videos"].items():
        pl_ids = list(vid.get("playlists", {}))
        pl_titles = [playlists.get(p, {}).get("title", "") for p in pl_ids]

        if pl_filter and not any(pl_filter in fold(t) for t in pl_titles):
            continue
        if ch_filter and ch_filter not in fold(vid.get("channel", "")):
            continue

        f_title = fold(vid["title"])
        f_song = vid.get("songArtist") or song_artist(vid["title"])
        f_channel = fold(vid.get("channel", ""))
        f_desc = fold(vid.get("description", ""))
        f_pls = fold(" ".join(pl_titles))
        blob = f"{f_title} {f_channel} {f_desc} {f_pls}"

        if any(bad in blob for bad in excluded):
            continue

        chapters = parse_chapters(vid.get("description", ""))

        score = 0.0
        matched_all = True
        best_chapter = None

        for term in terms:
            best = max(
                term_score(term, f_song, W_SONG),
                term_score(term, f_title, W_TITLE),
                term_score(term, f_channel, W_CHANNEL),
                term_score(term, f_pls, W_PLAYLIST),
                term_score(term, f_desc, W_DESC),
            )
            hit_chapter = next(
                ((s, l) for s, l in chapters if term in fold(l)), None
            )
            if hit_chapter:
                best = max(best, W_CHAPTER)
                if best_chapter is None:
                    best_chapter = hit_chapter
            if best == 0.0:
                matched_all = False
                break
            score += best

        if not matched_all or (terms and score == 0.0):
            continue

        # Naming a song or artist is the strongest signal there is: reward the
        # whole query landing inside the song/artist words, then every term
        # landing there in any order ("hendrix little wing").
        # A song name leads its title; an incidental word turns up late. Break
        # ties by how early the query lands in the song/artist words.
        if f_song:
            first = min((p for p in (f_song.find(t) for t in terms) if p >= 0),
                        default=-1)
            if first >= 0:
                score += W_SONG * 0.3 * (1 - first / len(f_song))

        phrase = " ".join(terms)
        if len(terms) > 1:
            if phrase in f_song:
                score += W_SONG * 1.5
            elif all(t in f_song for t in terms):
                score += W_SONG * 0.75
            if phrase in f_title:
                score += W_TITLE

        results.append(
            {
                "videoId": vid_id,
                "title": vid["title"],
                "channel": vid.get("channel", ""),
                "description": vid.get("description", ""),
                "publishedAt": vid.get("publishedAt", ""),
                "playlists": pl_titles,
                "chapter": best_chapter,
                "score": round(score, 2),
            }
        )

    return results


def snippet_for(description: str, terms: list[str], width: int) -> str:
    """A one-line description excerpt centred on the first matching term."""
    flat = re.sub(r"\s+", " ", description).strip()
    if not flat:
        return ""
    folded = fold(flat)
    pos = min(
        (folded.find(t) for t in terms if folded.find(t) >= 0),
        default=-1,
    )
    if pos < 0:
        return ""
    start = max(0, pos - width // 3)
    excerpt = flat[start : start + width]
    return ("…" if start else "") + excerpt.strip() + "…"


def video_url(video_id: str, seconds: int | None = None) -> str:
    url = f"https://www.youtube.com/watch?v={video_id}"
    return f"{url}&t={seconds}s" if seconds else url


def fmt_time(seconds: int) -> str:
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def cmd_search(args: argparse.Namespace) -> None:
    terms, excluded = parse_query(args.query)
    if not terms and not args.playlist and not args.channel:
        die("give me something to search for (or use --playlist / --channel).")

    index = load_index()
    results = search_index(index, terms, excluded, args.playlist, args.channel)

    if args.sort == "date":
        results.sort(key=lambda r: r["publishedAt"], reverse=True)
    else:
        results.sort(key=lambda r: (-r["score"], r["title"].lower()))

    results = results[: args.limit]

    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
        return

    c = Colors(sys.stdout.isatty() and not args.no_color)
    if not results:
        print(f"No matches for {' '.join(args.query)!r}.")
        print(f"{c.dim}Indexed {len(index['videos'])} videos "
              f"({index.get('syncedAt', '?')}). Try fewer words, or `sync`.{c.reset}")
        return

    width = min(shutil.get_terminal_size((100, 24)).columns, 100)

    for n, r in enumerate(results, 1):
        title = textwrap.shorten(r["title"], width - 6, placeholder="…")
        print(f"{c.bold}{c.green}{n:>2}.{c.reset} {c.bold}{title}{c.reset}")

        meta = " · ".join(filter(None, [r["channel"], " / ".join(r["playlists"][:2])]))
        if meta:
            print(f"    {c.dim}{textwrap.shorten(meta, width - 6, placeholder='…')}{c.reset}")

        if r["chapter"]:
            secs, label = r["chapter"]
            print(f"    {c.hit}↳ {fmt_time(secs)} {label}{c.reset}")

        snip = snippet_for(r["description"], terms, width - 10)
        if snip and not r["chapter"]:
            print(f"    {c.dim}{textwrap.shorten(snip, width - 6, placeholder='…')}{c.reset}")

        secs = r["chapter"][0] if r["chapter"] else None
        print(f"    {c.cyan}{video_url(r['videoId'], secs)}{c.reset}\n")

    if args.open:
        target = results[min(args.open, len(results)) - 1]
        secs = target["chapter"][0] if target["chapter"] else None
        url = video_url(target["videoId"], secs)
        print(f"Opening: {target['title']}")
        webbrowser.open(url)


def cmd_playlists(args: argparse.Namespace) -> None:
    index = load_index()
    c = Colors(sys.stdout.isatty())
    rows = sorted(index["playlists"].values(), key=lambda p: p["title"].lower())
    for pl in rows:
        if pl.get("saved"):
            origin = f"saved from {pl['channel']}" if pl.get("channel") else "saved"
        else:
            origin = f"yours, {pl['privacy']}"
        print(
            f"{c.bold}{pl['title']}{c.reset} "
            f"{c.dim}— {pl['itemCount']} videos, {origin}{c.reset}"
        )
    print(f"\n{len(rows)} playlists · {len(index['videos'])} unique videos "
          f"· synced {index.get('syncedAt', '?')}")


def cmd_auth(args: argparse.Namespace) -> None:
    if args.logout:
        for path in (TOKEN_PATH, INDEX_PATH):
            try:
                os.remove(path)
                print(f"Removed {path}")
            except FileNotFoundError:
                pass
        print("Signed out. Also revoke access at "
              "https://myaccount.google.com/permissions if you want it gone "
              "on Google's side.")
        return
    do_auth_flow()


# ─── CLI ──────────────────────────────────────────────────────────────────────


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="youtube_playlist_search.py",
        description="YouTube Playlist Search — search your playlists offline.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent(
            """\
            examples:
              %(prog)s auth
              %(prog)s sync
              %(prog)s little wing
              %(prog)s "stairway to heaven" --playlist lessons
              %(prog)s hendrix -beginner --channel "Marty Music"
              %(prog)s add https://youtube.com/playlist?list=PL…
            """
        ),
    )
    sub = p.add_subparsers(dest="cmd")

    a = sub.add_parser("auth", help="sign in to Google (one time)")
    a.add_argument("--logout", action="store_true", help="delete local token + index")
    a.set_defaults(func=cmd_auth)

    s = sub.add_parser("sync", help="download playlists into the local index")
    s.add_argument("--full", action="store_true",
                   help="re-fetch everything, ignoring the cache")
    s.add_argument("--include-likes", action="store_true",
                   help="also index your Liked videos")
    s.set_defaults(func=cmd_sync)

    pl = sub.add_parser("playlists", help="list the playlists in your index")
    pl.set_defaults(func=cmd_playlists)

    ad = sub.add_parser(
        "add",
        help="index a saved playlist (one you didn't create)",
        description="Saved playlists aren't returned by the API's 'my playlists' "
                    "call, so name them once with a URL or ID and every later "
                    "sync picks them up.",
    )
    ad.add_argument("playlist", nargs="+", metavar="URL_OR_ID")
    ad.set_defaults(func=cmd_add)

    rm = sub.add_parser("remove", help="stop indexing a saved playlist")
    rm.add_argument("playlist", nargs="+", metavar="URL_OR_ID")
    rm.set_defaults(func=cmd_remove)

    f = sub.add_parser("search", help="search the index (default command)")
    add_search_args(f)
    f.set_defaults(func=cmd_search)

    return p


def add_search_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("query", nargs="*", help='words, "quoted phrases", -exclusions')
    p.add_argument("--playlist", "-p", help="only this playlist (substring match)")
    p.add_argument("--channel", "-c", help="only this channel (substring match)")
    p.add_argument("--limit", "-n", type=int, default=15, help="max results (15)")
    p.add_argument("--sort", choices=("relevance", "date"), default="relevance")
    p.add_argument("--open", "-o", type=int, metavar="N",
                   help="open result N in your browser")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--no-color", action="store_true")


SHORT_FLAGS = {"-h", "-p", "-c", "-n", "-o"}


def protect_exclusions(argv: list[str]) -> list[str]:
    """Rewrite `-term` exclusions to `!term` so argparse doesn't claim them.

    Anything that looks like a real flag (-p, --json) is left alone; a value
    that follows a flag taking an argument is left alone too.
    """
    out: list[str] = []
    takes_value = False
    for tok in argv:
        if takes_value:
            takes_value = False
            out.append(tok)
            continue
        if tok.startswith("--") or tok in SHORT_FLAGS:
            takes_value = tok in {"-p", "-c", "-n", "-o"} or tok in {
                "--playlist", "--channel", "--limit", "--sort", "--open",
            }
            out.append(tok)
        elif re.match(r"^-[^\d-]", tok):
            out.append("!" + tok[1:])
        else:
            out.append(tok)
    return out


def main(argv: list[str]) -> None:
    known = {"auth", "sync", "playlists", "add", "remove", "search", "-h", "--help"}
    # Bare words mean "search for these words".
    if argv and argv[0] not in known and not argv[0].startswith("-"):
        argv = ["search"] + protect_exclusions(argv)
    elif argv and argv[0] == "search":
        argv = ["search"] + protect_exclusions(argv[1:])

    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return
    args.func(args)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except KeyboardInterrupt:
        print()
        sys.exit(130)
