---
name: browser-check
description: Check a frontend change in a real browser with the Playwright MCP server, at desktop and mobile widths, including console errors and failed /bff requests. Use after a UI change in services/frontend, or to reproduce a browser-only bug.
---

# Browser check

## 1. Get the app running

- The api must answer: `curl -sf http://localhost:8080/readyz`. If it doesn't, start it with
  `make up-core` (Postgres, migrations, api) and say so.
- For code you just changed, use the dev server: `npm run dev` in `services/frontend`, run in the
  background, on http://localhost:3000. On the `/mnt/c` checkout it only sees edits with
  `WATCHPACK_POLLING=true`, which `.claude/settings.json` sets. Without it the browser silently
  tests stale code.
- The compose frontend (http://localhost:3100) is a built image: it shows your change only
  after `make up` rebuilds it.

## 2. Check

With the Playwright MCP tools:

- Navigate to the changed route. Take an accessibility snapshot before clicking: prefer roles
  and labels to coordinates.
- Exercise the change at desktop (1280×800) and mobile (390×844) widths, and at 320 px when
  layout is the point.
- Check loading, error and empty states where the change touches them, plus keyboard focus.
- Read console errors and the network log: any failed `/bff/*` request is a finding.
- Save screenshots under `.playwright-mcp/` (gitignored), never in the repo root.

## 3. Report and clean up

Give the URL, the viewports checked, what you did, and the console and network evidence. If the
app or api couldn't be reached, say so: don't report it as verified. Stop the dev server you
started.
