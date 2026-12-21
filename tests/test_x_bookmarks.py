"""Offline tests for the X fetcher. The X API is mocked; fixtures are synthetic."""

import contextlib
import importlib.util
import io
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "bookmark-brief" / "scripts" / "x_bookmarks.py"


def load_module(home):
    os.environ["BOOKMARK_BRIEF_HOME"] = str(home)
    os.environ["X_CLIENT_ID"] = "test-client"
    spec = importlib.util.spec_from_file_location("x_bookmarks", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def days_ago(n):
    return (datetime.now(timezone.utc) - timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def tweet(tid, text, author="u1", created_at=None, **extra):
    return {"id": tid, "text": text, "author_id": author, "created_at": created_at or days_ago(1), **extra}


def args(cmd="fetch", since=None, max_posts=None, all=False, dry_run=False):
    return SimpleNamespace(cmd=cmd, since=since, max_posts=max_posts, all=all, dry_run=dry_run)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.mod = load_module(Path(self.tmp.name))
        self.mod.write_private_json(self.mod.TOKEN, {
            "access_token": "t", "refresh_token": "r", "expires_at": int(time.time()) + 3600,
            "user": {"id": "me", "username": "me"},
        })

    def tearDown(self):
        self.tmp.cleanup()

    def inbox(self):
        if not self.mod.INBOX.exists():
            return []
        return [json.loads(l) for l in self.mod.INBOX.read_text().splitlines()]

    def run_cmd(self, **kw):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            self.mod.cmd_fetch(args(**kw))
        self.stderr = err.getvalue()
        return self.mod.read_json(self.mod.STATE, {})


PAGE_1 = {
    "data": [
        tweet("300", "short teaser…", note_tweet={"text": "the full long post body"},
              entities={"urls": [{"expanded_url": "https://blog.example/post", "url": "https://t.co/a"},
                                 {"expanded_url": "https://x.com/alice/status/300/photo/1", "url": "https://t.co/p"}]},
              attachments={"media_keys": ["m1"]}),
        tweet("301", "long post with a link…", note_tweet={"text": "long body https://t.co/z", "entities": {"urls": [
                  {"expanded_url": "https://claude.example/blog/zero-trust", "url": "https://t.co/z"}]}},
              entities={"urls": [{"expanded_url": "https://x.com/bob/status/77/video/1", "url": "https://t.co/v"}]}),
        tweet("299", "my article", entities={"urls": [{"expanded_url": "https://x.com/i/article/42", "url": "https://t.co/b"}]}),
        tweet("298", "quoting this", referenced_tweets=[{"type": "quoted", "id": "100"}]),
    ],
    "includes": {
        "users": [{"id": "u1", "username": "alice", "name": "Alice"}, {"id": "u2", "username": "bob", "name": "Bob"}],
        "media": [{"media_key": "m1", "type": "photo", "url": "https://pbs.example/m1.jpg"}],
        "tweets": [tweet("100", "the quoted post", author="u2")],
    },
    "meta": {},
}
ARTICLE = {"data": [{"id": "299", "article": {"title": "On agents", "plain_text": "Article body."}}]}


class NormaliseTest(Base):
    def setUp(self):
        super().setUp()
        self.calls = []

        def fake_api_get(tok, path, params):
            self.calls.append((path, dict(params)))
            return ARTICLE if path == "/tweets" else PAGE_1

        self.mod.api_get = fake_api_get

    def test_item_shape(self):
        self.run_cmd(all=True)
        by = {i["key"]: i for i in self.inbox()}
        self.assertEqual(by["x:300"]["text"], "the full long post body")  # note_tweet wins
        self.assertEqual(by["x:300"]["links"], ["https://blog.example/post"])  # own media link dropped
        self.assertEqual(by["x:300"]["media"][0]["type"], "photo")
        self.assertEqual(by["x:300"]["url"], "https://x.com/alice/status/300")
        self.assertEqual(by["x:298"]["quoted"]["author"], "@bob")
        self.assertEqual(by["x:299"]["article"]["text"], "Article body.")
        self.assertNotIn("has_article", by["x:300"])
        self.assertEqual(by["x:301"]["links"], ["https://claude.example/blog/zero-trust"])  # note_tweet links, media dropped
        self.assertIn(("/tweets", {"ids": "299", "tweet.fields": "article"}), self.calls)

    def test_dry_run_writes_nothing(self):
        self.run_cmd(all=True, dry_run=True)
        self.assertFalse(self.mod.INBOX.exists())
        self.assertFalse(self.mod.STATE.exists())

    def test_token_file_is_private(self):
        self.assertEqual(oct(self.mod.TOKEN.stat().st_mode & 0o777), "0o600")


class ListTest(Base):
    """A simulated bookmark list, most recently bookmarked first, served the way X serves it."""

    def setUp(self):
        super().setUp()
        self.bookmarks = []  # list of (id, created_at), index 0 = most recently bookmarked
        self.requests = []
        self.x_cap_silent = False  # real X: the list just ends at 800, with no next_token

        def fake_api_get(tok, path, params):
            if path == "/tweets":
                return {"data": []}
            self.requests.append(params["max_results"])
            start = int(params.get("pagination_token", 0))
            end = start + params["max_results"]
            resp = {"data": [tweet(i, f"post {i}", created_at=c) for i, c in self.bookmarks[start:end]],
                    "includes": {"users": [{"id": "u1", "username": "alice"}]}, "meta": {}}
            if self.x_cap_silent:
                resp["data"] = resp["data"][:max(0, 800 - start)]
                if end < min(800, len(self.bookmarks)):
                    resp["meta"]["next_token"] = str(end)
            elif end < len(self.bookmarks):
                resp["meta"]["next_token"] = str(end)
            return resp

        self.mod.api_get = fake_api_get

    def save(self, n, age_days=1):
        """Bookmark n posts written age_days ago: they go on top of the list."""
        base = len(self.bookmarks)
        new = [(str(10_000 + base + i), days_ago(age_days)) for i in range(n)]
        self.bookmarks = new[::-1] + self.bookmarks
        return [i for i, _ in new]

    def keys(self):
        return [i["key"][2:] for i in self.inbox()]

    def rebookmark(self, index):
        """Remove a bookmark and add it again: it jumps to the top of the list."""
        entry = self.bookmarks.pop(index)
        self.bookmarks.insert(0, entry)
        return entry[0]

    def fetch(self, **kw):
        self.requests.clear()
        return self.run_cmd(**kw)

    # first import

    def test_first_import_needs_a_window(self):
        self.save(10)
        with self.assertRaises(self.mod.SetupError):
            self.mod.cmd_fetch(args())

    def test_first_import_all(self):
        self.save(250)
        state = self.fetch(all=True)
        self.assertEqual(len(self.keys()), 250)
        self.assertEqual(state["last_stop"], "end_of_list")

    def test_first_import_since_skips_old_posts_and_remembers_them(self):
        self.save(40, age_days=900)  # old backlog
        recent = self.save(20, age_days=30)
        state = self.fetch(since="12m")
        self.assertEqual(sorted(self.keys()), sorted(recent))
        self.assertEqual(len(state["skipped"]), 40)

    def test_first_import_max_posts(self):
        self.save(250)
        self.fetch(max_posts=30)
        self.assertEqual(len(self.keys()), 30)
        self.assertEqual(self.keys()[-1], self.bookmarks[0][0])  # newest saved is last in the inbox

    # refresh: starts where the last run left off

    def test_refresh_after_capped_import_does_not_go_back(self):
        self.save(250)
        self.fetch(max_posts=30)
        new = self.save(5)
        self.fetch()
        self.assertEqual(len(self.keys()), 35)
        self.assertEqual(self.keys()[-5:], new)

    def test_refresh_after_window_import_does_not_pull_skipped_posts(self):
        self.save(40, age_days=900)
        self.save(20, age_days=30)
        self.fetch(since="12m")
        self.fetch()
        self.assertEqual(len(self.keys()), 20)
        self.assertEqual(self.requests, [10])  # met a known post at once

    def test_window_never_applies_to_new_bookmarks(self):
        self.save(20, age_days=30)
        self.fetch(since="12m")
        old_post = self.save(1, age_days=2500)  # a 2019 post bookmarked today
        self.fetch()
        self.assertEqual(self.keys()[-1], old_post[0])

    def test_hundred_new_between_runs_are_all_captured(self):
        self.save(60)
        self.fetch(all=True)
        self.save(100)
        state = self.fetch()
        self.assertEqual(len(self.keys()), 160)
        self.assertEqual(len(set(self.keys())), 160)
        self.assertEqual(self.requests, [10, 50, 50])  # 110 read for 100 new
        self.assertEqual(state["last_stop"], "caught_up")

    def test_nothing_new_costs_one_small_request(self):
        self.save(300)
        self.fetch(all=True)
        self.fetch()
        self.assertEqual(self.requests, [10])

    def test_more_new_than_x_returns_warns_about_a_gap(self):
        self.save(20)
        self.fetch(all=True)
        self.save(900)
        state = self.fetch()
        self.assertEqual(state["last_stop"], "cap")
        self.assertIn("may be missing", self.stderr)
        self.assertEqual(len(self.keys()), 20 + 800)

    def test_rebookmarked_old_post_does_not_end_the_refresh(self):
        self.save(30)
        self.fetch(all=True)
        new = self.save(15)
        self.rebookmark(40)  # an old one, now on top of the 15 new
        state = self.fetch()
        self.assertEqual(self.keys()[-15:], new)
        self.assertEqual(len(set(self.keys())), 45)
        self.assertEqual(state["last_stop"], "caught_up")

    def test_silent_cap_at_800_still_warns(self):
        self.x_cap_silent = True
        self.save(20)
        self.fetch(all=True)
        self.save(900)
        state = self.fetch()
        self.assertEqual(state["last_stop"], "cap")
        self.assertIn("may be missing", self.stderr)

    def test_short_list_end_is_not_a_cap(self):
        self.save(3)
        self.fetch(all=True)
        self.save(2)
        state = self.fetch()
        self.assertEqual(state["last_stop"], "caught_up")
        self.assertNotIn("may be missing", self.stderr)

    def test_interrupted_run_does_not_duplicate_inbox_lines(self):
        self.save(10)
        self.fetch(all=True)
        self.save(3)
        self.mod.write_private_json(self.mod.STATE, {**self.mod.read_json(self.mod.STATE, {}),
                                                     "seen": sorted(self.keys())[:10]})
        with self.mod.INBOX.open("a") as f:  # inbox written, state not: as if the run stopped there
            f.write(json.dumps({"key": f"x:{self.bookmarks[0][0]}", "url": "u"}) + "\n")
        self.fetch()
        self.assertEqual(len(self.keys()), len(set(self.keys())))

    def test_other_account_is_refused(self):
        self.save(5)
        self.fetch(all=True)
        tok = self.mod.read_json(self.mod.TOKEN, None)
        tok["user"] = {"id": "someone-else", "username": "other"}
        self.mod.write_private_json(self.mod.TOKEN, tok)
        with self.assertRaises(self.mod.SetupError):
            self.mod.cmd_fetch(args())

    # backfill

    def test_backfill_adds_older_posts_before_the_rest(self):
        self.save(30, age_days=1500)  # oldest
        self.save(30, age_days=500)   # roughly last year
        recent = self.save(20, age_days=30)
        self.fetch(since="12m")
        newest = self.save(3)
        self.fetch()
        state = self.fetch(cmd="backfill", since="2y")
        keys = self.keys()
        self.assertEqual(len(keys), 20 + 3 + 30)
        self.assertEqual(keys[-3:], newest)  # most recently saved still at the end
        self.assertEqual(set(keys[:30]), {i for i, _ in self.bookmarks[23:53]})  # backlog at the front
        self.assertEqual(len(state["skipped"]), 30)  # the oldest stay left out
        self.fetch()
        self.assertEqual(self.requests, [10])  # refresh still stops at once

    def test_backfill_needs_a_window(self):
        self.save(10)
        self.fetch(all=True)
        with self.assertRaises(self.mod.SetupError):
            self.mod.cmd_fetch(args(cmd="backfill"))

    def test_since_parsing(self):
        p = self.mod.parse_since
        self.assertEqual(p("2025-01-01").year, 2025)
        self.assertLess(p("12m"), p("1m"))
        for bad in ("last year", "", "  "):
            with self.assertRaises(self.mod.SetupError):
                p(bad)

    def test_post_without_date_is_kept(self):
        self.bookmarks = [("1", "not a date"), ("2", days_ago(900))]
        self.fetch(since="12m")
        self.assertEqual(self.keys(), ["1"])


class SetupTest(Base):
    """The login flow end to end, with X's endpoints mocked and a fake browser."""

    def test_login_survives_stray_and_forged_requests_and_stores_a_private_token(self):
        import threading
        import urllib.parse
        import urllib.request

        os.environ["X_REDIRECT_URI"] = "http://127.0.0.1:8799/callback"
        self.addCleanup(os.environ.pop, "X_REDIRECT_URI")
        self.mod.TOKEN.unlink()
        sent = {}

        def fake_browser(url):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            sent.update({k: v[0] for k, v in q.items()})

            def visit():
                time.sleep(0.2)
                for path in ("/favicon.ico", "/callback?code=evil&state=forged",
                             f"/callback?code=abc&state={sent['state']}"):
                    try:
                        urllib.request.urlopen(f"http://127.0.0.1:8799{path}", timeout=5).read()
                    except Exception:
                        pass
            threading.Thread(target=visit, daemon=True).start()

        def fake_token_request(cfg, data):
            self.assertEqual(data["code"], "abc")
            self.assertTrue(data["code_verifier"])
            return {"access_token": "t", "refresh_token": "r", "expires_at": int(time.time()) + 3600}

        self.mod.webbrowser.open = fake_browser
        self.mod.token_request = fake_token_request
        self.mod.request_json = lambda *a, **k: {"data": {"id": "1", "username": "tester"}}
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            self.mod.cmd_setup(SimpleNamespace())
        self.assertEqual(sent["code_challenge_method"], "S256")
        self.assertNotIn("bookmark.write", sent["scope"])
        tok = self.mod.read_json(self.mod.TOKEN, None)
        self.assertEqual(tok["user"]["username"], "tester")
        self.assertEqual(oct(self.mod.TOKEN.stat().st_mode & 0o777), "0o600")
        self.assertEqual(oct(self.mod.HOME.stat().st_mode & 0o777), "0o700")

    def test_corrupt_state_gives_a_clear_error(self):
        self.mod.STATE.write_text("{not json")
        with self.assertRaises(self.mod.SetupError):
            self.mod.read_json(self.mod.STATE, {})


class ConfigureTest(Base):
    def test_rejects_values_that_could_inject_into_the_env_file(self):
        for bad in ("short", "has space", "x\nX_REDIRECT_URI=http://evil", "id;rm -rf ~"):
            with self.assertRaises(self.mod.SetupError):
                self.mod.cmd_configure(SimpleNamespace(client_id=bad, secret_from_stdin=False))

    def test_writes_a_private_env_file_the_loader_reads(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.mod.cmd_configure(SimpleNamespace(client_id="Abc123_-:xyz789", secret_from_stdin=False))
        self.assertEqual(oct(self.mod.ENV_FILE.stat().st_mode & 0o777), "0o600")
        os.environ.pop("X_CLIENT_ID")
        self.addCleanup(os.environ.__setitem__, "X_CLIENT_ID", "test-client")
        self.assertEqual(self.mod.load_config()["X_CLIENT_ID"], "Abc123_-:xyz789")


class RenewalTest(Base):
    def test_two_sessions_renewing_at_once_use_the_refresh_token_once(self):
        import threading
        self.mod.write_private_json(self.mod.TOKEN, {
            "access_token": "old", "refresh_token": "r1", "expires_at": int(time.time()) - 10,
            "user": {"id": "me", "username": "me"}})
        used = []

        def fake_token_request(cfg, data):
            used.append(data["refresh_token"])
            time.sleep(0.2)  # the other session arrives while this renewal is in flight
            return {"access_token": "new", "refresh_token": "r2", "expires_at": int(time.time()) + 3600}

        self.mod.token_request = fake_token_request
        cfg = {"X_CLIENT_ID": "test-client"}
        results = []
        threads = [threading.Thread(target=lambda: results.append(self.mod.access_token(cfg)["access_token"]))
                   for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(used, ["r1"])  # renewed once
        self.assertEqual(results, ["new", "new"])


class HttpTest(Base):
    def test_redirect_is_refused_so_the_token_never_follows_it(self):
        import http.server
        import threading

        class Redirector(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:1/elsewhere")
                self.end_headers()

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), Redirector)
        threading.Thread(target=srv.handle_request, daemon=True).start()
        self.addCleanup(srv.server_close)
        with self.assertRaises(RuntimeError) as cm:
            self.mod.request_json("GET", f"http://127.0.0.1:{srv.server_port}/x",
                                  headers={"Authorization": "Bearer secret"})
        self.assertIn("redirect", str(cm.exception))
        self.assertNotIn("secret", str(cm.exception))

    def test_network_error_is_a_clean_error(self):
        with self.assertRaises(RuntimeError):
            self.mod.request_json("GET", "http://127.0.0.1:1/nothing-listens-here")


if __name__ == "__main__":
    unittest.main()
