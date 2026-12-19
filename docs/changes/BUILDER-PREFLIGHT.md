# Builder read/edit and startup preflight

Apply on top of the previous budget-aware routing patch. The archive only
contains replacements/additions; it does not contain the whole harness.
No external dependencies or database migrations are required.

## What changed
- Builder structured actions support read_files and read_sections, or a final
  BuildBatch. Reads are limited to Workspace.snapshot() (no arbitrary paths,
  hidden holdouts, shell, credentials, or world calls). A task can only edit its
  assigned files. Startup repair may edit existing planned application
  Python files together, to correct caller/callee contracts.
- Initial prompts include a file/signature index, task dependencies, public
  requirements, and target sources, not all source bodies. Exact omitted mold
  and plan sections can be requested. Each action has a 5-step bound and read
  byte cap. Hard business tasks keep complete rules and exact tool schemas.
- Free providers with a configured combined token budget can use a reduced
  output allowance (at least 2048 available tokens), subject to local output
  validation. Paid routing and reservations are unchanged.
- The builder starts a private source snapshot with ProcessBackend, temporary
  state and dummy localhost MCP credentials. It checks Python syntax, startup,
  health, and advertised POST routes if OpenAPI is available. Static import
  diagnostics are advisory; actual process startup is authoritative.
- On failure the isolated startup traceback is provided to a read/edit loop.
  Accepted edits are checkpointed in a separate order-scoped journal. The
  candidate Git workspace and database release SHA change only after startup
  passes. Publication is recoverable across partial file application, commit or
  DB update. Existing discovery/mold/plan/repair checkpoints remain intact.
- Preflight runs before examination and after existing business repair commits
  before the next independent verification. Old pending business repairs are
  resumed first, rather than discarding their journal. Startup success is not a
  verification approval, and the release gate is unchanged.

## Install
From the harness repository, when no build is actively writing:

    unzip -o ~/Downloads/harness-builder-preflight.zip
    docker compose up -d --build harness

If source and env are bind-mounted, use docker compose up -d --no-build harness
instead. Do not remove data volumes. Optional .env setting:

    MAX_STARTUP_REPAIRS=4

The new startup repairs are counted as repair LLM usage and share the existing
paid budget / stage cap. MAX_STARTUP_REPAIRS limits accepted startup repair
rounds per committed candidate; malformed edit attempts also have a bounded
local retry. Requeue an existing failed order only if appropriate. A closed or
expired run cannot be released; local diagnostics may still be possible.

## Logs
Look for Builder read tools, Builder preflight rejected, Builder preflight passed,
Builder preflight checkpoint reused, and LLM adjusted output allowance.
Preflight journal: /data/products/<product hash>/orders/<order hash>/builder-preflight.json.
It contains source snapshots and diagnostics while in progress; don't send it
to an examiner or share unreviewed logs. On completion only the commit and
source hashes are retained.

## Tests
Run in the full harness container (from repository root):

    PYTHONPATH=src python tests/resilience/test_builder_preflight_offline.py
    PYTHONPATH=src python tests/resilience/test_routing_offline.py

Offline patch tests used the real read/edit, checkpoint and pipeline helper
code, existing Workspace/model definitions, a small actual Uvicorn app, and
mock LLM responses/local Git. Existing provider tests mock the LiteLLM router.
No live Sim Hours traffic, real paid API requests, or full current Halden Trail
candidate verification were performed.

ProcessBackend is not a security sandbox for arbitrary untrusted Python. Dummy
credentials and temporary state avoid intentional live business calls; they
do not provide OS-level filesystem/network isolation.
