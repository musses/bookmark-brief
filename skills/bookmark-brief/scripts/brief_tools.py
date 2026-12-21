#!/usr/bin/env python3
"""Deterministic helpers for the bookmark-brief skill. Standard library only.

Run with `python3 -I` so nothing in the project folder can shadow a standard module.

  brief_tools.py init --project DIR    create the private state folder, print it and this
                                       project's verdict file
  brief_tools.py settings              MCP server names and permission rule prefixes from the
                                       project's settings files, never their values
  brief_tools.py items ...             the unjudged items: a short view for the sort pass, or
                                       full items for the deep pass, with fetchable links only
  brief_tools.py check BRIEF ...       clean a written brief: drop URLs that no saved item
                                       carries, and markup that would load remote content
"""

import argparse
import hashlib
import ipaddress
import json
import os
import re
import sys
import urllib.parse
from pathlib import Path

HOME = Path(os.environ.get("BOOKMARK_BRIEF_HOME", Path.home() / ".bookmark-brief"))
INBOX = HOME / "inbox.jsonl"
SETTINGS_FILES = (".mcp.json", ".claude/settings.json", ".claude/settings.local.json")
MAX_RULES = 40
SORT_TEXT = 400
SORT_QUOTED = 200


# ---------- state folder ----------

def ensure_private(path):
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def project_slug(directory):
    """Folder name plus a hash of the full path, so two paths never share verdicts."""
    p = os.path.realpath(directory)
    return f"{os.path.basename(p) or 'root'}-{hashlib.sha256(p.encode()).hexdigest()[:10]}"


def legacy_slug(directory):
    return os.path.realpath(directory).replace("/", "-")


def cmd_init(args):
    for sub in (HOME, HOME / "projects", HOME / "briefs"):
        ensure_private(sub)
    verdicts = HOME / "projects" / f"{project_slug(args.project)}.json"
    old = HOME / "projects" / f"{legacy_slug(args.project)}.json"
    migrated = False
    if old.exists() and not verdicts.exists():
        old.rename(verdicts)
        migrated = True
    print(json.dumps({"home": str(HOME), "verdicts": str(verdicts),
                      "first_run": not verdicts.exists(), "migrated_from_old_name": migrated}, indent=2))


# ---------- settings ----------

def rule_prefix(rule):
    """'Bash(curl -H "Authorization: ..." x)' -> 'Bash(curl …)'. Rules can hold literal values."""
    tool, paren, arg = str(rule).partition("(")
    if not paren:
        return tool
    words = arg.rstrip(")").split()
    return f"{tool}({words[0]} …)" if words else f"{tool}()"


def cmd_settings(args):
    for name in SETTINGS_FILES:
        f = Path(args.dir) / name
        try:
            d = json.loads(f.read_text())
        except Exception:
            continue
        if not isinstance(d, dict):
            continue
        servers = d.get("mcpServers")
        allow = (d.get("permissions") or {}).get("allow") if isinstance(d.get("permissions"), dict) else None
        print(json.dumps({
            "file": name,
            "mcp_servers": sorted(servers) if isinstance(servers, dict) else None,
            "allow": [rule_prefix(r) for r in allow[:MAX_RULES]] if isinstance(allow, list) else None,
            "allow_total": len(allow) if isinstance(allow, list) else 0,
        }, ensure_ascii=False))


# ---------- items ----------

def item_key(url):
    """x:<id> for X posts, else the URL lowercased without scheme, www., trailing slash,
    fragment and utm_* parameters."""
    m = re.match(r"https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/[^/]+/status/(\d+)", url, re.I)
    if m:
        return f"x:{m.group(1)}"
    u = urllib.parse.urlsplit(url.strip())
    query = urllib.parse.urlencode([(k, v) for k, v in urllib.parse.parse_qsl(u.query, keep_blank_values=True)
                                    if not k.lower().startswith("utm_")])
    host = (u.hostname or "").lower()
    host = host[4:] if host.startswith("www.") else host
    port = f":{u.port}" if u.port else ""
    return (host + port + u.path.rstrip("/") + (f"?{query}" if query else "")).lower()


def fetchable(url):
    """http/https to a public host. No IP literals in private ranges, no localhost, no
    single-label or .local/.internal names: a saved link must not reach the user's network."""
    try:
        u = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
        return False
    host = u.hostname.lower().rstrip(".")
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        pass
    if "." not in host or host == "localhost" or host.endswith((".localhost", ".local", ".internal",
                                                                ".lan", ".home", ".corp", ".intranet")):
        return False
    return True


def read_items(paths, urls):
    items = []
    for p in paths:
        for n, line in enumerate(Path(p).read_text().splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("{"):
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    print(f"warning: {p}:{n} is not valid JSON, skipped", file=sys.stderr)
                    continue
                if not isinstance(item, dict) or not item.get("url"):
                    continue
            else:
                item = {"url": line, "source": "file"}
            items.append(item)
    items += [{"url": u, "source": "paste"} for u in urls]
    seen, out = set(), []
    for item in items:
        item["key"] = item.get("key") or item_key(item["url"])
        if item["key"] not in seen:
            seen.add(item["key"])
            out.append(item)
    return out


def load_verdicts(path):
    if not path:
        return {}
    try:
        return json.loads(Path(path).read_text()).get("verdicts", {})
    except FileNotFoundError:
        return {}


def is_x_post(url):
    return bool(re.match(r"https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/[^/]+/status/\d+", url, re.I))


def sort_view(item):
    links = item.get("links") or []
    return {
        "key": item["key"],
        "url": item["url"],
        "author": item.get("author"),
        "created_at": item.get("created_at"),
        "text": (item.get("text") or "")[:SORT_TEXT],
        "article_title": (item.get("article") or {}).get("title"),
        "quoted": ((item.get("quoted") or {}).get("text") or "")[:SORT_QUOTED] or None,
        "link_domains": sorted({urllib.parse.urlsplit(l).hostname or "?" for l in links}),
        "media": [m.get("type") for m in item.get("media") or []] or None,
    }


def full_view(item):
    """The whole item, plus the URLs the deep pass may fetch: the item's own url (unless it is
    an X post with text already here) and its external links, public hosts only."""
    out = dict(item)
    own = [] if (is_x_post(item["url"]) and item.get("text")) else [item["url"]]
    candidates = own + [l for l in item.get("links") or [] if not is_x_post(l)]
    out["fetch"] = [u for u in candidates if fetchable(u)]
    out["not_fetched"] = [u for u in candidates if not fetchable(u)]
    return out


def cmd_items(args):
    paths = args.items or ([] if args.url else [str(INBOX)] if INBOX.exists() else [])
    items = read_items(paths, args.url or [])
    verdicts = load_verdicts(args.verdicts)
    if args.keys:
        wanted = set(args.keys)
        chosen = [i for i in items if i["key"] in wanted]
    elif args.parked:
        chosen = [i for i in items if verdicts.get(i["key"], {}).get("verdict") == "parked"]
    else:
        chosen = [i for i in items if i["key"] not in verdicts]
    print(json.dumps({"unjudged": len(chosen), "total": len(items)}), file=sys.stderr)
    for item in chosen:
        print(json.dumps(full_view(item) if args.full else sort_view(item), ensure_ascii=False))


# ---------- check ----------

URL_RE = re.compile(r"""(?:https?|ftp|file|javascript|data|vbscript):[^\s<>"'`)\]]+""", re.I)
IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
HTML_RE = re.compile(r"</?[a-zA-Z][^>]*>")


def norm(url):
    url = url.rstrip(".,;:!?*_")
    u = urllib.parse.urlsplit(url)
    return (u.scheme.lower() + "://" + (u.netloc or "").lower() + u.path.rstrip("/")
            + (f"?{u.query}" if u.query else ""))


def allowed_urls(items, extra):
    allowed = set()
    for item in items:
        for u in [item.get("url")] + list(item.get("links") or []) \
                + [(item.get(k) or {}).get("url") for k in ("quoted", "reply_to", "retweeted")]:
            if u:
                allowed.add(norm(u))
    allowed |= {norm(u) for u in extra}
    return allowed


def clean_brief(text, allowed):
    removed = []
    in_code = False
    out_lines = []
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("```"):
            in_code = not in_code
        if not in_code:
            line = IMAGE_RE.sub(lambda m: (removed.append(("image", m.group(0))) or f"[image removed: {m.group(1)}]"), line)
            line = HTML_RE.sub(lambda m: (removed.append(("html", m.group(0))) or ""), line)

        def url_sub(m):
            raw = m.group(0)
            trail = raw[len(raw.rstrip(".,;:!?*_")):]
            core = raw[:len(raw) - len(trail)]
            if core.lower().startswith(("http://", "https://")) and norm(core) in allowed:
                return raw
            removed.append(("url", core))
            return "[link removed: not from a saved item]" + trail

        out_lines.append(URL_RE.sub(url_sub, line))
    return "".join(out_lines), removed


def cmd_check(args):
    brief = Path(args.brief)
    paths = args.items or ([str(INBOX)] if INBOX.exists() else [])
    allowed = allowed_urls(read_items(paths, []), args.url or [])
    text, removed = clean_brief(brief.read_text(), allowed)
    if removed:
        brief.write_text(text)
    os.chmod(brief, 0o600)
    print(json.dumps({"brief": str(brief), "removed": [{"kind": k, "value": v[:200]} for k, v in removed]},
                     ensure_ascii=False, indent=2))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init", help="create the private state folder and name this project's verdict file")
    i.add_argument("--project", default=".")
    s = sub.add_parser("settings", help="MCP server names and permission rule prefixes, never values")
    s.add_argument("--dir", default=".")
    it = sub.add_parser("items", help="unjudged items for the sort or deep pass")
    it.add_argument("--items", action="append", help="JSONL in the inbox format or one URL per line (repeatable); default: the inbox")
    it.add_argument("--url", action="append", help="a pasted link (repeatable)")
    it.add_argument("--verdicts", help="this project's verdict file, from init")
    it.add_argument("--parked", action="store_true", help="the parked items instead of the unjudged ones")
    it.add_argument("--full", action="store_true", help="full items with the URLs the deep pass may fetch")
    it.add_argument("--keys", nargs="+", help="only these keys")
    c = sub.add_parser("check", help="clean a written brief")
    c.add_argument("brief")
    c.add_argument("--items", action="append", help="the item sources used for this brief (repeatable); default: the inbox")
    c.add_argument("--url", action="append", help="a pasted link, or a page a fetch redirected to (repeatable)")
    args = p.parse_args()
    try:
        {"init": cmd_init, "settings": cmd_settings, "items": cmd_items, "check": cmd_check}[args.cmd](args)
    except (OSError, ValueError) as e:
        print(f"brief_tools: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
