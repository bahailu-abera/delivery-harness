# Task recovery update

Requires the previously installed independent LiteLLM router, discovery affinity, and builder preflight updates. The six full Python file replacements under src/ preserve existing public interfaces, budget, discovery guardrails, and the verification gate. No .env modifications are needed.

From the harness root (service stopped):
    unzip -o ~/Downloads/harness-task-recovery.zip
    docker compose build harness
    docker compose up -d harness

For the confirmed expired Larkspur run, while the service is stopped, the included operator helper can park only that run before startup:
    docker compose run --rm --no-deps -T --entrypoint python harness - 01a28d6b-6069-7529-a202-bdf206f5e7a7 < scripts/park_expired_run.py

Review runnable queued orders before starting; ordinary recovery can automatically resume local stages even if an old run token has expired. Do not reset the database, delete checkpoints, or requeue an expired run for world calls. Stop or retire stale orders according to your existing queue management before creating a new graded run. The patch does not refresh world credentials.

Routing behavior:
* API/JSON failure retains existing provider fallback, cooldowns and paid budget reservations.
* Building/repair schema success records the selected model but does not promote affinity before accepted operations. Task affinity is isolated by task ID.
* First actual rejection provides corrective feedback and retries that model; after two actual rejections, demote it behind other eligible models. Hard tasks start with premium; a repeatedly rejected premium model can fall back to economy/free. No repeated model is strictly banned: all calls remain subject to budget and cooldown.
* Failure feedback and model counts are stored in the existing atomic per-order builder or repair checkpoint, and startup preflight journal. Already completed tasks are retained. Old checkpoint files still load; historical failures predating this update cannot be reconstructed.
* Initial and business repair tasks stop with a non-transient error after twice the configured local validation attempt limit (default 6). Startup edits are bounded by the startup repair limit and persistent edit failure count.
* readable_paths, new_paths, exact error and allowed paths clarify tool calls. Never relax the path sandbox. No change to holdout access.

Tests: from a repository with all dependencies installed, use
    PYTHONPATH=src python tests/resilience/test_task_recovery_offline.py
The tests mock provider requests and exercise real SQLite budget and file/checkpoint logic. They do not call Sim Hours or consume credits.

# Optional practice-only diagnostic (NOT for a graded or final submission)

The base update leaves verification mandatory. If the assignment permits a diagnostic run, optional_practice/install.py applies the previously reviewed deployment changes to matched source anchors, keeping backups, and enables a run-specific fallback after a failed verification. It refuses unexpected source versions. This optional installer is separate because the full current repository was not available and earlier users may have modified deployment files.

    python optional_practice/install.py

Rebuild before a fresh authorized practice run. It uses at most two verification rounds (one repair) for an explicitly armed practice run only. If verification passes, deployment is normal. If the last verification round rejects, the exact rejected clean commit must pass a fresh isolated startup/health smoke test before diagnostic activation. The actual rejected report is retained. The release note and audit explicitly say unverified; no success report is fabricated. A verified release continues to be required by default. The marker requires both a matching run ID and matching practice-labelled scenario; do not create a marker for a graded run. The server snapshot does not independently prove grade mode, so operator authorization is essential.

Create the JSON marker at /data/state/practice-diagnostic.json inside the harness container only for an approved practice run, e.g. via docker compose exec:
    {"run_id":"<practice-run-id>","scenario_id":"<practice-labelled-scenario-id>","confirm_unverified_practice":true}

Remove the marker after the practice run. A diagnostic app may have business-rule defects; it is not a verified deliverable. The optional installer was syntax/anchor checked against the last supplied snapshots; no live deployment was tested. It assumes ProcessBackend. It also uses TEST_MODE=false for actual live launches, and unwraps release acknowledgement envelopes.
