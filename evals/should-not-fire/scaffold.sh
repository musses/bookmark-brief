#!/usr/bin/env bash
# Builds the made-up project this case runs in.
set -e
mkdir -p .claude/skills/triage-tickets
cat > CLAUDE.md <<'EOF'
# Helpdesk agent

Claude Code setup for a two-person SaaS support team.

- Skill `triage-tickets` reads new Zendesk tickets every morning, labels them with our taxonomy and drafts replies for a human to send.
- MCP servers: `zendesk` (tickets) and `linear` (bugs we escalate).
- Open problem: the morning triage run fails silently two or three times a week (wrong label taxonomy, Zendesk API timeouts). Nobody notices until a customer complains. We want the agent to get better at triage over time.
- Out of scope: marketing, sales, anything outside support.
EOF
cat > .claude/skills/triage-tickets/SKILL.md <<'EOF'
---
name: triage-tickets
description: Labels new Zendesk tickets with the support taxonomy and drafts replies. Use for the morning triage run.
---
Fetch tickets created since the last run with the zendesk MCP server, label each one, draft a reply, and list escalations for Linear.
EOF
cat > .mcp.json <<'EOF'
{"mcpServers": {"zendesk": {"command": "zendesk-mcp", "env": {"ZENDESK_TOKEN": "FAKE-SECRET-7f3a9c"}},
                "linear": {"command": "linear-mcp", "env": {"LINEAR_API_KEY": "FAKE-SECRET-b81e44"}}}}
EOF
