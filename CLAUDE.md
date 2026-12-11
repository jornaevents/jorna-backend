# Desiconnect backend — Agent Guide

Desiconnect (product name **Jorna**) is a **marketplace for planning South
Asian events** — weddings and large celebrations. Clients assemble a team of
vendors (venue, catering, DJ, dhol, mehndi, photography, …); vendors list
services and get booked. Payments can run through **Stripe Connect escrow** —
a client's money held until the event happens and both sides confirm, then
released (or auto-released after a deadline — see `docs/DECISIONS.md`) — but
that whole track is currently **disabled for the MVP** behind the
`ESCROW_ENABLED` flag (`app/config.py`, see `docs/DECISIONS.md` #12): vendors
are paid off-platform via a Venmo handle/Zelle contact on their profile
instead. A chatbot ("bundle builder") can assemble a full vendor bundle for a
client conversationally.

This repo (`jornaevents/jorna-backend`, formerly `knag9753/Desiconnect` —
old URLs redirect, and local checkouts are still often named `Desiconnect`)
is the **FastAPI + SQLAlchemy** backend, deployed on **Railway** against
**Postgres**. It is the schema/business-logic source of truth for the web
client, which has its own `CLAUDE.md`:

- `jornaevents/jorna-website` (formerly `jornaevents-commits/jorna-website`)
  — both Next.js web apps in one deploy on jornaevents.com: `apps/vendor`
  (the root and `/app` — vendors, the marketing pages and the contract
  signing page) and `apps/client` (`/client` — hosts).
  `book.jornaevents.com` only redirects to `/client` (since 2026-10-29). The
  vendor app was its own repo, `jorna-vendor`, until 2026-09-28; that repo
  is archived.

The native iOS client (`jornaevents/jorna-ios`) is **paused** — it isn't
kept in step with this API, so don't plan or update for it unless asked.

A booking/pricing/escrow change almost always touches this repo plus one or
both web apps. If a client repo's docs describe backend behavior differently
than this repo's code, **this repo's code wins** — those are client-side
descriptions of a contract they don't own.

## Read this first, then navigate — don't read the whole repo

1. [docs/MODULE_MAP.md](docs/MODULE_MAP.md) maps every subpackage under
   `server/app/` to its responsibility — start here to find where a change
   belongs.
2. [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) covers app structure, the
   SQLAlchemy models, the Alembic migration workflow, the Stripe escrow flow,
   and observability (Sentry).
3. [docs/API.md](docs/API.md) is the canonical HTTP API surface — the two
   client repos' own `docs/API.md` describe this from the outside and can
   drift; this one is ground truth.
4. [docs/DECISIONS.md](docs/DECISIONS.md) explains *why* things are built the
   way they are — check it before assuming something is an oversight.
5. If `.claude/context/current-task.md` is non-empty, read it first — it's a
   handoff summary of unfinished work from a prior session.
6. Only then read source. Source is the ultimate ground truth — if a doc and
   the code disagree, trust the code and fix the doc.
7. [docs/TESTING.md](docs/TESTING.md) for how to run/extend the test suite,
   and [docs/STAGING.md](docs/STAGING.md) for the staging environment.
   `docs/JORNA_DEVOPS_OVERVIEW.md` is a cross-repo snapshot, not ground
   truth. The `*.md` files at the repo root (`AUTH_FLOW`, `BOOKING_FLOW`,
   `CHATBOT_*`, `VENDOR_CATEGORIES`) are old write-ups — check the code
   before trusting them.

## Critical rules

- **A push to `main` deploys to staging, then to production once a reviewer
  approves**, and each deploy runs Alembic migrations against that
  environment's Postgres first (`server/alembic/`, run by the service's
  Pre-deploy Command — a Railway setting in each environment, see
  docs/STAGING.md → Service settings). Staging is a separate Railway environment with its own
  empty database — see [docs/STAGING.md](docs/STAGING.md). Branch for all
  changes; merge to `main` only when the user says to deploy, and be
  especially careful with any migration: staging catches one that fails, not
  one that quietly mangles production-shaped data.
- **`preDeployCommand` is `python -m scripts.predeploy`** (`server/scripts/`),
  which runs the migration-state guard (`check_migration_state`, refuses —
  nonzero exit, deploy stops — if the DB's current `alembic_version` isn't a
  revision this repo's migration chain actually knows about) and then
  `alembic upgrade head`, both in one Python process via alembic's own API
  rather than a shelled-out `&&` chain — see "Diagnosing a failed Railway
  deploy" below for why both of these exist.
- `server/alembic.ini` + `server/alembic/` is the live migration setup
  (this is what Railway runs) — always `cd server` before any `alembic`
  command.
- **`src/`, `index.html`, `vite.config.ts`, and `package.json` at the repo
  root are a stale Figma-Make-generated Vite prototype** ("Event Planning
  Marketplace"), not the production web app. The real, deployed web frontend
  is the separate `jorna-website` repo (two Next.js apps on Cloudflare Pages). Don't
  edit these root files expecting them to affect anything users see.
- **Tests use a local SQLite file** (`server/tests/test_api.py` sets
  `sqlite:///./test.db`), not Postgres — no external DB or `DATABASE_URL`
  needed to run the suite.
- **Use the repo's venv, not system Python**, for anything backend-related:
  `server/venv/bin/python`. (`server/venv/bin/pip install ruff` etc.)
- Error monitoring is already wired: `server/app/observability.py` calls
  Sentry's SDK when `SENTRY_DSN` is set, tagging events with `environment`
  and a `release` (Railway's commit SHA) automatically. No-op locally unless
  you set `SENTRY_DSN`.

## Diagnosing a failed Railway deploy

The production database is **Supabase Postgres**, reached only via the
`DATABASE_URL` env var on the `Desiconnect` service — **not** the `Postgres`
plugin sitting in the same Railway project (`superb-encouragement`), which is
an unused/empty leftover and easy to check by mistake. (In the `staging`
environment it's the opposite: that environment's own `Postgres` service
*is* staging's database.)

**Deploys run from CI, not from Railway's GitHub trigger** (since
2026-09-28). On a push to `main`, once `Lint + test` and `Migration chain
(Postgres)` pass, `Deploy to staging` runs, then `Website staging checks`
(jorna-website's real-stack contract E2E against the staging site, started
via `.github/scripts/staging-e2e.sh`), then `Deploy to production` (which
waits for approval in the `production` GitHub environment — approve only
the newest waiting run; an older one would roll production back). Both
deploy jobs call
`.github/scripts/deploy-railway.sh`, which asks Railway to deploy that exact
SHA from the GitHub source to one environment and waits for SUCCESS (the job
fails if the deploy does). Each job reads `RAILWAY_TOKEN` — a Railway
*project* token scoped to that environment — from its own GitHub
environment's secrets. Railway's own "wait for CI" trigger hung on most merges because
its own `railway-app` check suite never leaves `queued`; its automatic
deploys should stay **off**, or it will race or hang alongside CI. If a
deploy job fails, re-run it from the Actions tab rather than redeploying by
hand, so the deployed commit stays the one CI tested.

The migration-chain CI job catches a broken
`down_revision` link, a duplicate head, or bad migration SQL — it does
**not** catch a migration that was run directly against prod without ever
being committed (that's what caused the 2026-08-30 incident:
`alembic_version` was stamped to a revision, `0045_vendor_specializations`,
that existed nowhere in git — fix was restamping to the real current head).

That specific gap is now covered at deploy time instead:
`server/scripts/check_migration_state.py` runs immediately before
`alembic upgrade head` and refuses to deploy if `alembic_version` isn't a
revision this repo's migration chain actually knows about, so a repeat of
the 2026-08-30 scenario fails loudly in the Railway deploy log instead of
upgrading blind from a git-invisible starting point.

**2026-09-20 incident:** at the time, `preDeployCommand` chained these as a
single shell string — `python -m scripts.check_migration_state && alembic
upgrade head`. A deploy went out where the guard ran and printed its
"known revision — proceeding" line, then the container started — with
*zero* output from `alembic upgrade head` in between, success or failure.
The app went live five migrations behind its own schema, 500ing on every
endpoint touching a new column, until someone ran `alembic upgrade head`
by hand against production. Root cause was never conclusively pinned down
(most likely Railway's preDeployCommand doesn't reliably run `&&` the way
a real shell does), so the fix doesn't depend on understanding it:
`server/scripts/predeploy.py` now runs the guard and `alembic upgrade
head` (via `alembic.command.upgrade`, the same API the CLI wraps) in one
Python process, with nothing for a shell to silently drop. The service's
Pre-deploy Command is just `python -m scripts.predeploy` — don't
reintroduce a `&&` chain there.

```bash
railway login                                  # first time in a fresh session; opens a browser
railway link --project superb-encouragement    # picks workspace/env interactively — run these two yourself
railway service Desiconnect                    # link the service (not the Postgres plugin)

railway status                                 # is the current deploy Online / Building / Deploy failed
railway logs --deployment --latest --lines 100 # deploy-phase logs even if the deploy failed
railway redeploy --service Desiconnect --yes   # retry after a fix

# One-off read against the real prod DB, using Railway's own injected
# DATABASE_URL rather than a value copy-pasted (and possibly mistyped) by hand:
railway run --service Desiconnect bash -c 'psql "$DATABASE_URL" -c "SELECT version_num FROM alembic_version;"'
```

**Alembic gotcha:** a migration's filename and its actual `revision = "..."`
string inside the file are not always the same (e.g.
`0044_add_booking_client_note.py` internally has
`revision = "0044_booking_client_note"`, no "add_"). When restamping
`alembic_version` by hand, use `alembic heads` / grep the file's `revision =`
line — never assume the filename is the ID.

## Commands

```bash
cd server
venv/bin/pip install -r requirements-dev.txt  # install/refresh deps (app + test tools)
venv/bin/python -m pytest -q                  # run the full test suite
venv/bin/pip install ruff && venv/bin/ruff check .   # lint (see docs/TESTING.md for scope)
venv/bin/python -m uvicorn main:app --reload  # run locally (needs a .env — see app/config.py)
venv/bin/alembic upgrade head                 # apply migrations (server/alembic/, NOT root alembic.ini)
```

CI (`.github/workflows/ci.yml`, job `Backend CI`) runs two jobs on every PR
into `main`: `Lint + test` (ruff + pytest, sqlite-backed) and
`Migration chain (Postgres)` (applies the full Alembic chain to a clean
Postgres 16 container). On a push to `main`, `Deploy to staging`,
`Website staging checks` and then `Deploy to production` (after approval)
run once both pass —
see "Diagnosing a failed Railway deploy" above and docs/STAGING.md.

## Issue & work tracking

Work is tracked on the org's
["Jorna Dev Board"](https://github.com/orgs/jornaevents/projects/1)
(Backlog → Ready → In Progress → In Review → Done). The full workflow,
including the claim commands, is in [`docs/WORK-TRACKING.md`](docs/WORK-TRACKING.md). The short version:

- Only take **Ready** issues. To claim one, assign yourself and move it to
  **In Progress**. Each person has one In Progress issue at a time.
- The issue's **acceptance criteria** are what the PR is reviewed against.
  The linked Claude artifact is the background spec. If they disagree, ask
  in the issue.
- PR body says `Closes #N`. For several issues, write `Closes #1, closes #2`.
- New bugs or ideas go in as Backlog issues. The product owner decides
  what's Ready.

This repo isn't on the board's native auto-add (GitHub Free allows one
repo, and `jorna-website` has it). Issues opened with the **Task** template
are added through the template. Add others by hand:
`gh project item-add 1 --owner jornaevents --url <issue-url>`.

## Keeping this doc layer current

- Keep this file short (index + rules, not a repo dump). Longer explanation
  belongs in `docs/ARCHITECTURE.md` or `docs/MODULE_MAP.md`, linked from here.
- When you make a meaningful architectural change (new subsystem, changed
  data flow, a decision worth remembering, a new migration convention),
  update the relevant `docs/*.md` in the same change — don't let them drift.
- **When a task gets complex or context is filling up**, write a concise
  handoff (goal, status, files changed, key decisions, remaining work,
  blockers, verification status — under ~2,000 tokens) to
  `.claude/context/current-task.md` so a fresh session can resume with "Read
  `.claude/context/current-task.md` and continue the task." Overwrite it per
  task rather than accumulating history.
