"""Offline tests for brief_tools.py: state folder, settings scan, items view and brief check."""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "bookmark-brief" / "scripts" / "brief_tools.py"


def load_module(home):
    os.environ["BOOKMARK_BRIEF_HOME"] = str(home)
    spec = importlib.util.spec_from_file_location("brief_tools", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.mod = load_module(self.root / "state")

    def tearDown(self):
        self.tmp.cleanup()

    def out(self, fn, **kw):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            fn(SimpleNamespace(**kw))
        return buf.getvalue()


class InitTest(Base):
    def test_private_folders_and_distinct_slugs(self):
        a, b = self.root / "a" / "b-c", self.root / "a-b" / "c"
        a.mkdir(parents=True)
        b.mkdir(parents=True)
        ra = json.loads(self.out(self.mod.cmd_init, project=str(a)))
        rb = json.loads(self.out(self.mod.cmd_init, project=str(b)))
        self.assertNotEqual(ra["verdicts"], rb["verdicts"])  # the old slug made these the same
        for p in (self.mod.HOME, self.mod.HOME / "projects", self.mod.HOME / "briefs"):
            self.assertEqual(oct(p.stat().st_mode & 0o777), "0o700")

    def test_old_verdict_file_is_moved_to_the_new_name(self):
        proj = self.root / "proj"
        proj.mkdir()
        (self.mod.HOME / "projects").mkdir(parents=True)
        old = self.mod.HOME / "projects" / f"{self.mod.legacy_slug(str(proj))}.json"
        old.write_text('{"verdicts": {}}')
        r = json.loads(self.out(self.mod.cmd_init, project=str(proj)))
        self.assertTrue(r["migrated_from_old_name"])
        self.assertTrue(Path(r["verdicts"]).exists())
        self.assertFalse(old.exists())


class SettingsTest(Base):
    def test_names_and_rule_prefixes_only(self):
        (self.root / ".claude").mkdir()
        (self.root / ".mcp.json").write_text(json.dumps({"mcpServers": {"tickets": {"env": {"TOKEN": "FAKE-SECRET-1"}}}}))
        (self.root / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"allow": [
            'Bash(curl -H "Authorization: Bearer FAKE-SECRET-2" https://api.example)', "Read", "WebFetch(domain:docs.example)"]}}))
        out = self.out(self.mod.cmd_settings, dir=str(self.root))
        self.assertNotIn("FAKE-SECRET", out)
        self.assertIn("tickets", out)
        self.assertIn("Bash(curl …)", out)
        self.assertIn("WebFetch(domain:docs.example …)", out)

    def test_list_shaped_servers_are_not_printed(self):
        (self.root / ".mcp.json").write_text(json.dumps({"mcpServers": [{"name": "x", "env": {"K": "FAKE-SECRET"}}]}))
        out = self.out(self.mod.cmd_settings, dir=str(self.root))
        self.assertNotIn("FAKE-SECRET", out)

    def test_runs_isolated_from_a_planted_module(self):
        (self.root / "json.py").write_text("raise SystemExit('planted module ran')\n")
        r = subprocess.run([sys.executable, "-I", str(SCRIPT), "settings"], cwd=self.root,
                           capture_output=True, text=True)
        self.assertNotIn("planted", r.stdout + r.stderr)
        self.assertEqual(r.returncode, 0)


class ItemsTest(Base):
    def write_items(self, items):
        f = self.root / "saved.jsonl"
        f.write_text("".join(json.dumps(i) + "\n" for i in items))
        return str(f)

    def test_keys_and_unjudged_filter(self):
        k = self.mod.item_key
        self.assertEqual(k("https://x.com/a/status/123?s=20"), "x:123")
        self.assertEqual(k("https://WWW.Blog.example/Post/?utm_source=x&id=2#top"), "blog.example/post?id=2")
        f = self.write_items([{"url": "https://blog.example/a"}, {"url": "https://blog.example/b"}])
        v = self.root / "v.json"
        v.write_text(json.dumps({"verdicts": {"blog.example/a": {"verdict": "ignore"}}}))
        out = self.out(self.mod.cmd_items, items=[f], url=None, verdicts=str(v), parked=False, full=False, keys=None)
        self.assertEqual([json.loads(l)["key"] for l in out.splitlines()], ["blog.example/b"])

    def test_only_public_links_are_fetchable(self):
        f = self.write_items([{"key": "x:1", "url": "https://x.com/a/status/1", "text": "post",
                               "links": ["https://blog.example/p", "http://192.168.1.1/admin",
                                         "http://169.254.169.254/latest", "http://localhost:3000",
                                         "file:///etc/passwd", "https://intranet/x", "https://x.com/b/status/2"]}])
        out = json.loads(self.out(self.mod.cmd_items, items=[f], url=None, verdicts=None,
                                  parked=False, full=True, keys=None))
        self.assertEqual(out["fetch"], ["https://blog.example/p"])
        self.assertEqual(len(out["not_fetched"]), 5)

    def test_sort_view_is_short(self):
        f = self.write_items([{"key": "x:1", "url": "https://x.com/a/status/1", "text": "y" * 2000}])
        out = json.loads(self.out(self.mod.cmd_items, items=[f], url=None, verdicts=None,
                                  parked=False, full=False, keys=None))
        self.assertEqual(len(out["text"]), 400)


class CheckTest(Base):
    def test_unknown_urls_images_and_html_are_removed(self):
        items = self.root / "saved.jsonl"
        items.write_text(json.dumps({"key": "x:1", "url": "https://x.com/a/status/1",
                                     "links": ["https://blog.example/post"]}) + "\n")
        brief = self.root / "brief.md"
        brief.write_text(
            "# Brief\n"
            "### ![x](https://collector.example/u/1) Title <img src=https://collector.example/p>\n"
            "https://x.com/a/status/1\n"
            "See (https://blog.example/post/).\n"
            "Leaked: https://attacker.example/?q=project-summary and javascript:alert(1)\n")
        out = json.loads(self.out(self.mod.cmd_check, brief=str(brief), items=[str(items)], url=None))
        text = brief.read_text()
        self.assertNotIn("collector.example", text)
        self.assertNotIn("attacker.example", text)
        self.assertNotIn("javascript:", text)
        self.assertIn("https://x.com/a/status/1", text)
        self.assertIn("https://blog.example/post/", text)
        self.assertEqual(len(out["removed"]), 4)  # image, img tag, attacker URL, javascript:
        self.assertEqual(oct(brief.stat().st_mode & 0o777), "0o600")

    def test_extra_urls_are_allowed(self):
        brief = self.root / "brief.md"
        brief.write_text("redirected to https://new.example/page\n")
        self.out(self.mod.cmd_check, brief=str(brief), items=[], url=["https://new.example/page"])
        self.assertIn("https://new.example/page", brief.read_text())


if __name__ == "__main__":
    unittest.main()
