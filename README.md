# bookmark-brief

A Claude Code skill that reads the links you saved for later against the project you are working in, and tells you which ones deserve your time.

You bookmark a post about a new agent technique "to read later". Months later it is one of hundreds. Run `/bookmark-brief` inside your project and Claude reads the backlog with that project's CLAUDE.md, skills, agents and MCP servers in view. It sorts every item, reads the most promising ones in depth, and writes a brief: what each one is, what it would change or challenge in your setup, and a verdict (build, try, read or ignore). Digging deeper or building it is your next message in the same session.

The idea comes from `/whats-new`-style skills that read release notes against a project's setup. This one does the same for sources you picked yourself.

## Quick start (no X account needed)

Install:

```
/plugin marketplace add <this repo>
/plugin install bookmark-brief@bookmark-brief
```

Releases are tagged (`v0.2.0`, …). To pin one, point the marketplace at a tag or commit as described in Claude Code's plugin documentation, or copy the skill folder from a tagged release (see [Threat model](#threat-model)).

Or copy `skills/bookmark-brief/` into `~/.claude/skills/` (all projects) or `.claude/skills/` (one project).

Then, inside a project, paste a few links you saved:

```
/bookmark-brief https://… https://… https://…
```

You get a brief within a few minutes. If it is useful, connect X so your bookmarks come in by themselves.

## Connect X bookmarks

Run `/bookmark-brief setup`. It checks what you already have (an X developer account, an app, a client ID), starts from there, and writes the config file for you. The manual steps, with the exact settings, are in [x-setup.md](skills/bookmark-brief/references/x-setup.md).

X charges for API access: reading your own bookmarks costs $0.001 per post when this was written, so you need a small credit balance (a few dollars lasts months).

## Use

```
/bookmark-brief                      # new X bookmarks, read against this project
/bookmark-brief 30                   # read 30 in depth instead of 15
/bookmark-brief https://… https://…  # just these links
/bookmark-brief saved.txt            # a file of URLs, or JSONL in the inbox format
/bookmark-brief parked               # the items it could not judge from the post alone
```

Each project keeps its own verdicts, so running it in two repos gives two different briefs from the same bookmarks.

## How a brief is made

1. **Sort pass.** Every bookmark not yet judged in this project is read from its post text alone, no page fetches, and placed in one group: likely, can't tell, not for you, or elsewhere (relevant to another project the setup knows about).
2. **Deep pass.** The top 15 are read in full, linked pages included, against the project's setup. The skill takes the depth each item needs and says where its analysis stops, so you know what a follow-up session should answer.
3. **Brief.** Written to `~/.bookmark-brief/briefs/`, with a short summary in the session. Sections: worth your time, not for you, for elsewhere, couldn't judge from the post, next in line, couldn't read. Every item carries its link.

Items judged in a project are never read again there. Likely items that did not fit in this run lead the next one.

## How far back it goes

The first import asks for a window, because a long-time X user can have years of bookmarks that no longer matter: posts from the last 12 months (recommended), your N most recent bookmarks, or everything X returns (your 800 most recent).

The window filters on the date a post was written, since X does not say when you bookmarked it. It covers the backlog only: anything you bookmark after the first import comes in on the next run, whatever its age. Older bookmarks can be added later with `backfill --since 2025-01-01`.

## What a refresh costs

X returns bookmarks in the order you saved them, newest first. A refresh reads down that list until it meets a bookmark it has seen before, then stops, so everything saved since the last run comes in and nothing is read twice.

| Run | Reads | Cost at $0.001/post |
|---|---|---|
| First import or backfill | up to the window, at most your 800 most recent | at most $0.80 |
| Refresh, nothing new | one request of 10 | $0.01 |
| Refresh, 100 new | 10, then 50, then 50, stopping at the first known one | $0.11 |

If more bookmarks were saved since the last run than X will return, the brief opens with a warning.

## What it reads, and what it can't

| Saved item | What the brief gets |
|---|---|
| Post, long post | Full text |
| X Article | Title and body |
| Quoted post | Its text |
| Linked page | Fetched and read; paywalls and login walls are reported as partial |
| Thread | The bookmarked post only |
| Image, video | Nothing beyond the post text, for now |

Every item carries an evidence status (complete, partial, unavailable), and an item that could not be read is listed as such and never judged.

## Threat model

Everything you save is written by someone else, and the skill reads it inside a Claude Code session that also holds your project's context and your tools. That is the point of the skill and also its main risk: a post or page could contain text written to steer the agent reading it.

What the skill does about it:

- Saved content (posts, articles, fetched pages, issue tracker results, earlier verdicts) is treated as data. Commands and install steps are quoted, never run, and content that addresses the agent is flagged in the brief.
- It fetches only the `http`/`https` URLs attached to each saved item, exactly as given. It never builds or extends a URL and never follows links found inside a page, so it has no route for sending your context out through a fetch.
- It reads MCP server names and permission rules from your settings with a small script, so tokens and env values in those files never enter the session. It never reads its own credential files.
- It stops at the brief. It installs nothing, changes no config and writes only to `~/.bookmark-brief/`.
- The X fetcher asks for read-only scopes, uses OAuth 2.0 with PKCE and a loopback callback that ignores requests without the right state, and stores its token in a private folder (`0700`, token `0600`).

What it cannot guarantee:

- These are instructions to a model, not a sandbox. A well-crafted injection could still mislead the agent, and the skill runs with whatever tools and permissions your session has.
- Claude Code's permission prompts are part of the defence. If you run with permission checks off, nothing stands between a misled agent and your tools. Run it in a normal or auto permission mode.
- A brief can be wrong because the material was wrong. Treat verdicts as a reading, not as verified fact.

Installing a plugin means trusting its instructions, scripts and future updates. Pin to a release tag and read the diff before moving to a new one. This plugin has no hooks and no MCP servers, and its script uses only the Python standard library.

## Files

```
~/.bookmark-brief/
  inbox.jsonl           saved items, newest save at the end
  x.env                 X app client ID (written by `x_bookmarks.py configure`)
  x-token.json          X login, chmod 600
  x-state.json          bookmarks already fetched or left out
  projects/<slug>.json  verdicts per project
  briefs/               the written briefs
```

## Tests

```bash
python3 -m unittest discover -s tests
```

## License

MIT
