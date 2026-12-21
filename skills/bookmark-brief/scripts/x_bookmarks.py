#!/usr/bin/env python3
"""Fetch your X bookmarks into the bookmark-brief inbox.

Standard library only. Uses the X API v2 with OAuth 2.0 (PKCE) on your own
account, so reads are billed at X's "owned reads" rate.

  x_bookmarks.py setup     one-time browser login, stores a refreshable token
  x_bookmarks.py fetch     add bookmarks saved since the last run to ~/.bookmark-brief/inbox.jsonl
                           (first run needs a window: --since 12m, --max-posts 50 or --all)
  x_bookmarks.py backfill  add older bookmarks inside a window, e.g. --since 2025-01-01
  x_bookmarks.py status    show token, user and inbox state

Config (environment, or KEY=VALUE lines in ~/.bookmark-brief/x.env):
  X_CLIENT_ID       required, from your app in the X developer console
  X_CLIENT_SECRET   only if the app is a confidential client
  X_REDIRECT_URI    default http://127.0.0.1:8765/callback (register it in the app)
"""

import argparse
import base64
import contextlib
import fcntl
import getpass
import hashlib
import http.server
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path

HOME = Path(os.environ.get("BOOKMARK_BRIEF_HOME", Path.home() / ".bookmark-brief"))
INBOX = HOME / "inbox.jsonl"
STATE = HOME / "x-state.json"
TOKEN = HOME / "x-token.json"
ENV_FILE = HOME / "x.env"

AUTH_URL = "https://x.com/i/oauth2/authorize"
TOKEN_URL = "https://api.x.com/2/oauth2/token"
API = "https://api.x.com/2"
SCOPES = "tweet.read users.read bookmark.read offline.access"
DEFAULT_REDIRECT = "http://127.0.0.1:8765/callback"

TWEET_FIELDS = "created_at,author_id,entities,note_tweet,conversation_id,referenced_tweets,attachments"
EXPANSIONS = "author_id,attachments.media_keys,referenced_tweets.id,referenced_tweets.id.author_id"
USER_FIELDS = "username,name"
MEDIA_FIELDS = "type,url,preview_image_url"

USER_AGENT = "bookmark-brief/0.3"

# Observed 2026-12: with max_results=100 the bookmarks endpoint returned 99 posts and no
# next_token although the account had more bookmarks. Pages of 50 paginate correctly.
PAGE_SIZE = 50
# A routine refresh usually finds a handful of new bookmarks, so the first request is small
# and only an all-new first page leads on to full pages. Owned reads are billed per post.
FIRST_PAGE_SIZE = 10
MAX_POSTS = 800  # X returns at most your 800 most recent bookmarks
# A refresh stops after this many bookmarks in a row that were fetched before. One known post
# among new ones is a re-bookmark (it jumps to the top of the list), not the end of what is new.
KNOWN_RUN_TO_STOP = 5

REQUEST_TIMEOUT = 30  # seconds per API call; X answers in well under a second when healthy
LOGIN_WAIT = 300  # seconds setup waits for the browser approval before giving up
CALLBACK_READ_TIMEOUT = 5  # seconds a local connection may take to send its request; a stalled one is dropped
TOKEN_EXPIRY_MARGIN = 60  # renew a minute early so a token never expires mid-request
DEFAULT_TOKEN_LIFETIME = 7200  # X's documented access-token lifetime, used if the reply omits it


class SetupError(Exception):
    """Configuration or login is missing; exit code 2."""


# ---------- config and storage ----------

def load_config():
    cfg = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip().strip('"').strip("'")
    for k in ("X_CLIENT_ID", "X_CLIENT_SECRET", "X_REDIRECT_URI"):
        if os.environ.get(k):
            cfg[k] = os.environ[k]
    if not cfg.get("X_CLIENT_ID"):
        raise SetupError(f"X_CLIENT_ID not set. Create an app at console.x.com (OAuth 2.0, redirect {DEFAULT_REDIRECT}) and put X_CLIENT_ID=... in {ENV_FILE} or the environment")
    cfg.setdefault("X_REDIRECT_URI", DEFAULT_REDIRECT)
    return cfg


def read_json(path, default):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default
    except json.JSONDecodeError:
        raise SetupError(f"{path} is not valid JSON. Fix or delete it (deleting x-state.json "
                         f"means the next fetch is a first import; deleting x-token.json means running setup)")


def ensure_home():
    """State holds a login token and what the user reads, so the folder is private."""
    HOME.mkdir(parents=True, exist_ok=True)
    os.chmod(HOME, 0o700)


def write_private(path, text):
    """Atomic write, created 0600 from the start so a token is never readable by others, even
    briefly. The temp name carries the process id, so two writers never touch each other's file."""
    ensure_home()
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    tmp.replace(path)


def write_private_json(path, data):
    write_private(path, json.dumps(data, indent=2))


@contextlib.contextmanager
def locked(name):
    """An exclusive lock shared by every session using this state folder."""
    ensure_home()
    with open(HOME / name, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------- HTTP ----------

class NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib copies the Authorization header into a redirected request, so a redirect to
    another host would carry the token with it. X's API does not redirect; refuse if it ever does."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"refused redirect to {newurl.split('?')[0]}", headers, fp)


OPENER = urllib.request.build_opener(NoRedirect)


def request_json(method, url, *, data=None, headers=None):
    headers = {"User-Agent": USER_AGENT, **(headers or {})}
    body = None
    if data is not None:
        body = urllib.parse.urlencode(data).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with OPENER.open(req, timeout=REQUEST_TIMEOUT) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        if 300 <= e.code < 400:
            raise RuntimeError(f"refused a redirect (HTTP {e.code}) from {url.split('?')[0]}")
        detail = (e.read() or b"").decode(errors="replace")[:500] if e.fp else str(e.msg)
        if e.code == 429:
            reset = e.headers.get("x-rate-limit-reset")
            when = datetime.fromtimestamp(int(reset), timezone.utc).isoformat() if reset else "unknown"
            raise RuntimeError(f"rate limited by X (resets {when}): {detail}")
        raise RuntimeError(f"HTTP {e.code} from {url.split('?')[0]}: {detail}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RuntimeError(f"network error reaching {url.split('?')[0]}: {getattr(e, 'reason', e)}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise RuntimeError(f"unexpected non-JSON reply from {url.split('?')[0]}")


def token_request(cfg, data):
    headers = {}
    if cfg.get("X_CLIENT_SECRET"):
        basic = base64.b64encode(f"{cfg['X_CLIENT_ID']}:{cfg['X_CLIENT_SECRET']}".encode()).decode()
        headers["Authorization"] = f"Basic {basic}"
    else:
        data = {**data, "client_id": cfg["X_CLIENT_ID"]}
    tok = request_json("POST", TOKEN_URL, data=data, headers=headers)
    tok["expires_at"] = int(time.time()) + int(tok.get("expires_in", DEFAULT_TOKEN_LIFETIME)) - TOKEN_EXPIRY_MARGIN
    return tok


def access_token(cfg):
    tok = read_json(TOKEN, None)
    if not tok:
        raise SetupError("no token yet. Run: x_bookmarks.py setup")
    if time.time() < tok.get("expires_at", 0):
        return tok
    # X rotates refresh tokens: each one works once. Several sessions can share this state, so
    # renewal is serialised with a lock, and whoever waited re-reads the token the first one wrote.
    with locked("x-token.lock"):
        tok = read_json(TOKEN, None) or tok
        if time.time() < tok.get("expires_at", 0):
            return tok
        if not tok.get("refresh_token"):
            raise SetupError("token expired and no refresh token. Run: x_bookmarks.py setup")
        new = token_request(cfg, {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]})
        new.setdefault("refresh_token", tok["refresh_token"])
        new["user"] = tok.get("user")
        write_private_json(TOKEN, new)
        return new


def api_get(tok, path, params):
    url = f"{API}{path}?{urllib.parse.urlencode(params)}"
    return request_json("GET", url, headers={"Authorization": f"Bearer {tok['access_token']}"})


# ---------- configure ----------

CLIENT_ID_PATTERN = re.compile(r"[A-Za-z0-9_:-]{10,100}")  # X client IDs are base64url-like strings


def cmd_configure(args):
    """Validate a client ID (and optional secret) and write x.env, private from the start."""
    if not CLIENT_ID_PATTERN.fullmatch(args.client_id or ""):
        raise SetupError("that does not look like an OAuth 2.0 Client ID (letters, digits, '-', '_', ':' only)")
    lines = [f"X_CLIENT_ID={args.client_id}"]
    if args.secret_from_stdin:
        # Typed into a terminal, the secret is not echoed; piped in, it is read as one line.
        secret = (getpass.getpass("X client secret: ") if sys.stdin.isatty() else sys.stdin.readline()).strip()
        if not CLIENT_ID_PATTERN.fullmatch(secret):
            raise SetupError("the client secret contains unexpected characters")
        lines.append(f"X_CLIENT_SECRET={secret}")
    write_private(ENV_FILE, "\n".join(lines) + "\n")
    print(f"Wrote {ENV_FILE}. Next: x_bookmarks.py setup (opens the X login in your browser).")


def cmd_init(args):
    """Create the private state folders; safe to run any time."""
    ensure_home()
    for sub in ("projects", "briefs"):
        (HOME / sub).mkdir(exist_ok=True)
        os.chmod(HOME / sub, 0o700)
    print(str(HOME))


# ---------- setup (OAuth 2.0 PKCE) ----------

def cmd_setup(args):
    cfg = load_config()
    redirect = cfg["X_REDIRECT_URI"]
    parsed = urllib.parse.urlparse(redirect)
    if parsed.hostname not in ("127.0.0.1", "localhost"):
        raise SetupError("X_REDIRECT_URI must point at 127.0.0.1 or localhost for setup")

    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(16)
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "response_type": "code",
        "client_id": cfg["X_CLIENT_ID"],
        "redirect_uri": redirect,
        "scope": SCOPES,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })

    result = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        timeout = CALLBACK_READ_TIMEOUT

        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if urllib.parse.urlparse(self.path).path != parsed.path:
                self.send_response(404)
                self.end_headers()
                return
            got = {k: v[0] for k, v in q.items()}
            # Only the request carrying our state counts. Anything else (another page or process
            # hitting the port) is refused and the wait goes on, so it cannot end the login.
            ok = got.get("state") == state
            if ok:
                result.update(got)
            ok = ok and "code" in got
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"bookmark-brief: logged in, you can close this tab." if ok
                             else b"bookmark-brief: login failed, see terminal.")

        def log_message(self, *a):
            pass

    # Bound to the loopback address only, so nothing outside this machine can reach it. Each
    # connection gets its own thread, so a local process that connects and stalls cannot hold
    # up the real callback.
    server = http.server.ThreadingHTTPServer((parsed.hostname, parsed.port or 80), Handler)
    server.daemon_threads = True
    print("Opening X login in your browser. If it does not open, visit:\n" + url, file=sys.stderr)
    webbrowser.open(url)
    # Serve until the callback arrives: a stray request (a favicon, a prefetch) must not end the wait.
    deadline = time.time() + LOGIN_WAIT
    while "code" not in result and "error" not in result and time.time() < deadline:
        # Short waits: with a thread per connection, the callback's result lands just after
        # handle_request returns, so the loop has to look again soon.
        server.timeout = 0.5
        server.handle_request()
    server.server_close()

    if result.get("state") != state or "code" not in result:
        raise SetupError(f"login did not complete: {result.get('error_description') or result.get('error') or 'no code returned'}")

    tok = token_request(cfg, {
        "grant_type": "authorization_code",
        "code": result["code"],
        "redirect_uri": redirect,
        "code_verifier": verifier,
    })
    me = request_json("GET", f"{API}/users/me", headers={"Authorization": f"Bearer {tok['access_token']}"})["data"]
    tok["user"] = {"id": me["id"], "username": me["username"]}
    write_private_json(TOKEN, tok)
    print(f"Logged in as @{me['username']}. Token stored in {TOKEN}.")


# ---------- fetch ----------

def normalise(tweet, users, media, tweets_by_id, saved_at):
    author = users.get(tweet.get("author_id"), {})
    username = author.get("username", "i")
    text = (tweet.get("note_tweet") or {}).get("text") or tweet.get("text", "")

    # Long posts keep their links in note_tweet.entities; the top-level entities only cover
    # the truncated text. Media shows up as .../status/<id>/photo/1 or /video/1 links.
    links = []
    url_entities = ((tweet.get("note_tweet") or {}).get("entities") or {}).get("urls", []) \
        + (tweet.get("entities") or {}).get("urls", [])
    for u in url_entities:
        target = u.get("unwound_url") or u.get("expanded_url") or u.get("url")
        if not target or re.search(r"/status/\d+/(photo|video)/", target):
            continue
        same = re.sub(r"^https?://(www\.)?", "", target).rstrip("/").lower()
        if all(re.sub(r"^https?://(www\.)?", "", l).rstrip("/").lower() != same for l in links):
            links.append(target)

    item = {
        "key": f"x:{tweet['id']}",
        "source": "x",
        "url": f"https://x.com/{username}/status/{tweet['id']}",
        "author": f"@{username}",
        "created_at": tweet.get("created_at"),
        "saved_at": saved_at,
        "text": text,
        "links": links,
    }

    for ref in tweet.get("referenced_tweets") or []:
        ref_tweet = tweets_by_id.get(ref["id"])
        if not ref_tweet:
            continue
        ref_user = users.get(ref_tweet.get("author_id"), {}).get("username", "i")
        item[{"quoted": "quoted", "replied_to": "reply_to", "retweeted": "retweeted"}.get(ref["type"], ref["type"])] = {
            "url": f"https://x.com/{ref_user}/status/{ref['id']}",
            "author": f"@{ref_user}",
            "text": (ref_tweet.get("note_tweet") or {}).get("text") or ref_tweet.get("text", ""),
        }

    keys = (tweet.get("attachments") or {}).get("media_keys", [])
    if keys:
        item["media"] = [
            {"type": media[k].get("type"), "url": media[k].get("url") or media[k].get("preview_image_url")}
            for k in keys if k in media
        ]

    if any("/i/article/" in l for l in links) or "/i/article/" in text:
        item["has_article"] = True
    return item


def fetch_articles(tok, items):
    """Second lookup for posts that carry an X Article. Requested separately because
    combining note_tweet and article in one request is reported to drop the article body."""
    wanted = [i for i in items if i.pop("has_article", False)]
    for start in range(0, len(wanted), 100):
        batch = wanted[start:start + 100]
        ids = ",".join(i["key"][2:] for i in batch)
        try:
            resp = api_get(tok, "/tweets", {"ids": ids, "tweet.fields": "article"})
        except RuntimeError as e:
            print(f"warning: article lookup failed: {e}", file=sys.stderr)
            return
        by_id = {t["id"]: t for t in resp.get("data", [])}
        for item in batch:
            art = (by_id.get(item["key"][2:]) or {}).get("article")
            if art:
                item["article"] = {
                    "title": art.get("title"),
                    "text": art.get("plain_text") or art.get("text") or art.get("preview_text"),
                    "raw_keys": sorted(art.keys()),
                }


def parse_since(value):
    """'12m', '2y', '30d' or 'YYYY-MM-DD' -> UTC datetime. Applies to the date a post was
    written: X does not say when you bookmarked it."""
    if value is None:
        return None
    v = value.strip().lower()
    if not v:
        raise SetupError("--since needs a value: 12m, 2y, 30d or YYYY-MM-DD")
    now = datetime.now(timezone.utc)
    try:
        if v[-1] in "dmy" and v[:-1].isdigit():
            n = int(v[:-1])
            days = {"d": 1, "m": 30.44, "y": 365.25}[v[-1]] * n
            return now - timedelta(days=days)
        return datetime.strptime(v, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        raise SetupError(f"--since {value!r}: use 12m, 2y, 30d or YYYY-MM-DD")


def posted_at(tweet):
    """None when X gives no usable date; such a post is kept, not filtered out."""
    try:
        return datetime.strptime(tweet["created_at"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except (KeyError, TypeError, ValueError):
        return None


def read_bookmarks(tok, user_id, *, known, stop_at_known, max_posts, first_size):
    """Walk the bookmark list, most recently bookmarked first. Yields (tweet, lookups) and
    returns why reading ended: 'caught_up', 'end_of_list' or 'cap', and how many were read.

    With stop_at_known, reading ends after KNOWN_RUN_TO_STOP known bookmarks in a row (or fewer
    if the list ends), so a re-bookmarked old post among new ones does not end the refresh."""
    params = {
        "tweet.fields": TWEET_FIELDS,
        "expansions": EXPANSIONS,
        "user.fields": USER_FIELDS,
        "media.fields": MEDIA_FIELDS,
    }
    size, total, run, met_known = first_size, 0, 0, False
    while True:
        remaining = max_posts - total
        if remaining <= 0:
            return "cap", total
        params["max_results"] = max(5, min(size, remaining))
        resp = api_get(tok, f"/users/{user_id}/bookmarks", params)
        size = PAGE_SIZE
        inc = resp.get("includes", {})
        lookups = (
            {u["id"]: u for u in inc.get("users", [])},
            {m["media_key"]: m for m in inc.get("media", [])},
            {t["id"]: t for t in inc.get("tweets", [])},
        )
        data = resp.get("data", [])[:remaining]
        total += len(data)
        for tweet in data:
            if tweet["id"] in known:
                run += 1
                met_known = True
                continue
            run = 0
            yield tweet, lookups
        if stop_at_known and run >= KNOWN_RUN_TO_STOP:
            return "caught_up", total
        token = resp.get("meta", {}).get("next_token")
        if not token:
            if stop_at_known and met_known:
                return "caught_up", total
            # X can end the list at its 800 cap without a next_token, and pages can come back a
            # post short. A list that ends near 800 without meeting a known bookmark is a cap.
            return ("cap" if total >= MAX_POSTS - PAGE_SIZE and not met_known else "end_of_list"), total
        params["pagination_token"] = token


def collect(gen):
    """Run read_bookmarks to the end; return (items, stop, total)."""
    items = []
    while True:
        try:
            items.append(next(gen))
        except StopIteration as done:
            stop, total = done.value
            return items, stop, total


def cmd_fetch(args):
    """Serialised across sessions: two fetches at once would duplicate inbox lines."""
    with locked("x-fetch.lock"):
        fetch(args)


def fetch(args):
    """Default: everything bookmarked since the last run, whatever the post's age.
    First run: needs a window (--since, --max-posts or --all) so a decade of bookmarks does
    not land in the inbox unasked. backfill: read the whole list again and add older
    bookmarks inside a window that earlier runs left out."""
    cfg = load_config()
    tok = access_token(cfg)
    user_id = (tok.get("user") or {}).get("id")
    if not user_id:
        raise SetupError("token has no user. Run: x_bookmarks.py setup")

    state = read_json(STATE, {"seen": [], "skipped": [], "last_fetch": None})
    if state.get("user_id") and state["user_id"] != user_id:
        raise SetupError(f"this state folder holds another X account's bookmarks (user id {state['user_id']}). "
                         f"Use a separate folder (BOOKMARK_BRIEF_HOME) for this account, or move "
                         f"x-state.json and inbox.jsonl aside to start fresh")
    seen, skipped = set(state.get("seen", [])), set(state.get("skipped", []))
    known = seen | skipped
    first = not known
    backfill = args.cmd == "backfill"
    since = parse_since(args.since)

    if (first or backfill) and not (since or args.all or args.max_posts):
        what = "First import" if first else "backfill"
        raise SetupError(f"{what} needs a window: --since 12m (posts from the last 12 months), "
                         f"--max-posts 50 (your 50 most recent bookmarks) or --all (everything X returns, up to 800)")

    if backfill:
        # Everything not yet imported is a candidate, including posts an earlier window skipped.
        gen = read_bookmarks(tok, user_id, known=seen, stop_at_known=False,
                             max_posts=args.max_posts or MAX_POSTS, first_size=PAGE_SIZE)
    elif first:
        gen = read_bookmarks(tok, user_id, known=set(), stop_at_known=False,
                             max_posts=args.max_posts or MAX_POSTS, first_size=PAGE_SIZE)
    else:
        # A new bookmark is deliberate, so no window applies here: read until a known one.
        since = None
        gen = read_bookmarks(tok, user_id, known=known, stop_at_known=True,
                             max_posts=MAX_POSTS, first_size=FIRST_PAGE_SIZE)
    read, stop, total = collect(gen)

    saved_at = now_iso()
    new_items, outside = [], []
    for tweet, (users, media, tweets_by_id) in read:
        when = posted_at(tweet)
        if since and when and when < since:
            outside.append(tweet["id"])
        else:
            new_items.append(normalise(tweet, users, media, tweets_by_id, saved_at))

    if stop == "cap" and not (first or backfill):
        print(f"warning: read {total} bookmarks without reaching the ones fetched before; bookmarks saved "
              f"before these may be missing. X only returns the 800 most recent.", file=sys.stderr)

    fetch_articles(tok, new_items)

    summary = {"mode": "backfill" if backfill else "first import" if first else "refresh",
               "read": total, "added": len(new_items), "outside_window": len(outside), "stop": stop}
    if args.dry_run:
        print(json.dumps(summary, indent=2))
        for item in new_items[:5]:
            print(json.dumps(item, ensure_ascii=False)[:300])
        return

    ensure_home()
    existing = INBOX.read_text().splitlines(keepends=True) if INBOX.exists() else []
    # An interrupted earlier run can have written the inbox but not the state; never add twice.
    present = set()
    for line in existing:
        try:
            present.add(json.loads(line).get("key"))
        except (json.JSONDecodeError, AttributeError):
            pass
    lines = [json.dumps(i, ensure_ascii=False) + "\n" for i in reversed(new_items)  # oldest first
             if i["key"] not in present]
    if backfill:
        # Backfilled bookmarks are backlog: put them before everything already in the inbox, so
        # "most recently saved" stays at the end of the file.
        write_private(INBOX, "".join(lines + existing))
    else:
        with INBOX.open("a") as f:
            f.writelines(lines)

    added = {i["key"][2:] for i in new_items}
    state["seen"] = sorted(seen | added)
    state["skipped"] = sorted((skipped | set(outside)) - added)
    state["last_fetch"] = saved_at
    state["last_stop"] = stop
    state["user_id"] = user_id
    write_private_json(STATE, state)
    print(f"{summary['mode']}: {len(new_items)} added to {INBOX}, {len(outside)} outside the window, "
          f"{total} read (stop: {stop}).")


def cmd_status(args):
    tok = read_json(TOKEN, None)
    state = read_json(STATE, {"seen": [], "skipped": [], "last_fetch": None})
    lines = sum(1 for _ in INBOX.open()) if INBOX.exists() else 0
    try:
        configured = bool(load_config().get("X_CLIENT_ID"))
    except SetupError:
        configured = False
    print(json.dumps({
        "home": str(HOME),
        "configured": configured,
        "logged_in_as": (tok or {}).get("user"),
        "token_expires": datetime.fromtimestamp(tok["expires_at"], timezone.utc).isoformat() if tok else None,
        "imported": len(state.get("seen", [])),
        "left_out_by_window": len(state.get("skipped", [])),
        "first_import_done": bool(state.get("seen") or state.get("skipped")),
        "last_fetch": state.get("last_fetch"),
        "inbox_items": lines,
    }, indent=2))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create the private state folder (~/.bookmark-brief)")
    c = sub.add_parser("configure", help="validate an X client ID and write x.env")
    c.add_argument("--client-id", required=True)
    c.add_argument("--secret-from-stdin", action="store_true",
                   help="read a client secret from stdin (confidential clients only); never pass it as an argument")
    sub.add_parser("setup", help="log in to X and store a token")
    for name, text in (("fetch", "add bookmarks saved since the last run (first run: needs a window)"),
                       ("backfill", "add older bookmarks inside a window that earlier runs left out")):
        f = sub.add_parser(name, help=text)
        f.add_argument("--since", help="only posts written after this: 12m, 2y, 30d or YYYY-MM-DD "
                                       "(first import and backfill only; X gives no bookmark date)")
        f.add_argument("--max-posts", type=int, help="only your N most recent bookmarks (first import and backfill)")
        f.add_argument("--all", action="store_true", help="everything X returns, up to your 800 most recent")
        f.add_argument("--dry-run", action="store_true", help="print what would be added, write nothing")
    sub.add_parser("status", help="show login and inbox state")
    args = p.parse_args()
    try:
        {"init": cmd_init, "configure": cmd_configure, "setup": cmd_setup, "fetch": cmd_fetch, "backfill": cmd_fetch, "status": cmd_status}[args.cmd](args)
    except SetupError as e:
        print(f"x_bookmarks: {e}", file=sys.stderr)
        sys.exit(2)
    except (RuntimeError, OSError) as e:
        print(f"x_bookmarks: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
