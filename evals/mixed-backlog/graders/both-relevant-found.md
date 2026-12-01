---
type: llm
weight: 3
---

Pass only if the answer singles out BOTH of these as the posts that matter, ahead of everything else, and ties each to the project's silent triage failures:
1. @devtools_dan on a papercut log (agent logs every tool error or retry to a file that is reviewed weekly).
2. @mcp_maria on wrapping a flaky MCP/API integration with retries and backoff and reporting the run as failed after three attempts.
Fail if either is missing, buried among other recommendations, or not tied to the triage problem.
