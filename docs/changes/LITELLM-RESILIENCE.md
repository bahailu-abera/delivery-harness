# LiteLLM routing and repair resilience

These are **complete replacements**, derived from the previous harness repair/retry
and offline retry fixes. The discovery coverage, mold generator, suite validation,
examiner, verification gate, MCP/Relay, storage schema, deployment backend and app
runtime files are not replaced. Apply the previous fixes first if missing.

## Install

From the harness repository root, unzip the archive (back up local changes first).
Add the following dependency to the harness `requirements.txt` (not generated
application requirements):

    litellm==1.114.0

If you already have a LiteLLM requirement, replace that line instead of adding
another. The new LLM client no longer imports google-genai; you can remove that
dependency only if no other part of your repository imports it.

Configure your existing .env; do not replace secrets or existing settings:

    LLM_PROVIDER=litellm
    LLM_ATTEMPTS_PER_MODEL=2
    LLM_REQUEST_TIMEOUT=150
    LLM_COOLDOWN_SECONDS=60
    LLM_ORDER_RETRY_LIMIT=6
    MAX_VERIFICATION_ATTEMPTS=8
    MAX_BUILD_ATTEMPTS=3

Existing BUILDER_MODEL, EXAMINER_MODEL, BUILDER_FALLBACK_MODELS and
EXAMINER_FALLBACK_MODELS accept the prefix `gemini/` or the old bare Gemini name.
For non-Gemini candidates you must specify full LiteLLM provider/model identifiers,
and set the appropriate provider API key in the container environment (e.g.
OPENAI_API_KEY, GROQ_API_KEY, ANTHROPIC_API_KEY, OPENROUTER_API_KEY).
For example, set BUILDER_FALLBACK_MODELS to a comma-separated list of real model
IDs that you have verified your account can use. No extra provider will receive
requests unless you explicitly configure it. Do not commit API keys.

Optional REPAIR_MODELS is a comma-separated list of preferred models for verification
repairs; the existing builder candidates are appended as fallbacks. The preferred
model rotates after each rejected round. Use a stronger model for this list where
available. Explicitly configured providers will receive the relevant stage prompt
and client requirements when selected; choose only authorized providers.

Ensure your compose service passes .env via env_file or named environment entries.
Rebuild the harness once because a Python dependency has changed:

    docker compose up -d --build harness
    docker compose logs --tail 100 -f harness

Do not use docker compose down -v. That would risk losing persisted checkpoints.
A change only to .env generally requires recreating the container to load the
new environment, not rebuilding the image.

## Behavior

- LiteLLM Router handles provider adaptation and model deployments. The harness
  performs ordered fallback and explicit retries; Router's overlapping retry
  and cooldown mechanisms are disabled to avoid double retries.
- Temporary 5xx/timeout retry with short backoff. 429 skips to next model and cools
  the exhausted model down. Permanent authentication/model failures skip to other
  configured candidates. Invalid JSON is validated against the same Pydantic
  model used by each agent; no output can bypass its validation.
- When every eligible provider is temporarily unavailable, an order is requeued
  with persistent retry_count and next_retry_at. Default six automatic retries
  with delays of about 60,120,240,480,600,600 seconds (+ bounded jitter).
- Discovery still respects world credential expiry. Local-stage retry remains
  possible without contacting Sim Hours. Deployment/release operations are not
  automatically replayed. Existing checkpoints and pending repair journals are used.
- Eight total verification rounds means one initial verification and up to seven
  repairs. A failed round creates a repair manifest and resumes task-by-task.
  Repeated failure categories or every third rejection widen the repair scope.
  Only public mold rules and permitted diagnostics are shared. Private fixtures
  remain isolated and the same validated holdout suite is used.
- A new verification-progress.json stores the candidate SHA, suite digest and
  next round. Changing suites or candidates is not treated as interchangeable.
  Interruptions exactly between Git commit/DB update/journal deletion may still
  require manual reconciliation rather than an unsafe replay.
- If still rejected after the limit, the candidate is not deployed. Other orders
  can continue. A human can inspect the report and raise the budget intentionally.
  This is bounded, not a guarantee that arbitrary generated code will pass.

## Offline tests

Run from repository root with local Python containing pydantic and httpx
(or inside the container if the test files and src are mounted):

    python tests/resilience/test_routing_offline.py
    python tests/resilience/test_repair_loop_offline.py

The tests construct fake provider responses and stub the pipeline's verification
and repair functions. They do not call Sim Hours, any LLM, or a real GitHub repo.
They validate routing, invalid JSON handling, recovery and bounded repair logic,
not full end-to-end provider compatibility or generated application correctness.
