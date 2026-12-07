---
name: change-summary
description: Write the short HTML summary of a change, covering what changed, its impact and the architecture it touches; an ML experiment also gets its evaluation setup, a data sample and its metrics. Use at the end of every feature, fix or experiment (before the PR), and whenever asked to summarize changes.
argument-hint: "[slug]"
---

# Change summary (HTML)

The owner reads every change summary as a short HTML page in `docs/summaries/`. That folder is
gitignored: never `git add -f` a summary.

## Context

- Branch: !`git branch --show-current`
- Commits: !`git log --oneline origin/main..HEAD`
- Files: !`git diff --stat origin/main...HEAD`
- Uncommitted: !`git status --short`

## Write it

1. Copy `.claude/skills/change-summary/template.html` to
   `docs/summaries/<YYYY-MM-DD>-<slug>.html`. Use `$ARGUMENTS` as the slug, or name the change in
   two to four words. If the same change already has a summary, update that file instead.
2. Fill it, and delete every section and placeholder that does not apply:
   - **Header:** the branch, PR number (if there is one) and date. A verdict of one or two sentences:
     what changed, why, and whether it is ready.
   - **What changed:** one row per area: Airflow, the api, predictor, frontend, schema, specs,
     infra, research or the Claude setup.
   - **Impact:** users and contracts (`specs/openapi/*`), data and schema, operations (a merge to
     `main` deploys), risk and rollback.
   - **Architecture:** only the paths this change touches, with the real component names. Mark new
     parts `new` and altered ones `changed`, and add two or three sentences on how they work together
     now.
   - **ML experiments** (training or evaluating a model, `research/`, the predictor's model), three
     more sections:
     - **How it was evaluated:** question, label, data window and time split, features, baselines,
       metrics with their direction, tooling.
     - **Data sample:** five to ten real rows and the class balance.
     - **Results:** the model against baselines, with the main metric as bars, plus what holds and
       the caveats.
   - **Verification:** each check with its real result, taken from `/verify`. A skipped check says
     skipped.
3. Check the page: it opens offline, reads in one or two screens, and has no placeholder left
   (`grep -n -E '[A-Z]{4,}' <file>` finds them; real acronyms are fine).

## Rules

- Short and plain: a sentence over a paragraph, a table over prose, numbers with units. No
  history of how you got there.
- Every number comes from a command you ran or a file it wrote (a test run, a notebook report, a
  query). If you didn't measure it, leave it out or write "not measured".
- Self-contained: inline CSS, no scripts, no external fonts or CDNs. A plot an experiment already
  saved goes in as a `data:` URI, and only if it says more than the table.
- No secrets, connection strings, personal data or raw API payloads. Data samples are curated
  PLK/weather rows or aggregates.
- In the final message, give the file's absolute path and a two- or three-line summary of it.
