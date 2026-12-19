# Stage-aware model routing and persistent paid API budget

Complete replacement files based on the previous LiteLLM resilience patch and
the latest known mold/examiner fixes. Discovery, policy response parsing, the
Sim Hours contract, release gate, deployment backend, existing checkpoints,
and database order logic are unchanged. No new Python dependencies.

## Install
Unzip from the delivery-harness repository root. Back up any local edits first.
Keep your existing Gemini/Groq/OpenRouter key and candidate settings.
The new files automatically create a paid-usage table in the existing
/data/state/harness.db when a paid candidate is enabled with a key.

Add these settings to .env (replace existing entries rather than duplicating):
```dotenv
LLM_PAID_ENABLED=false
LLM_PAID_BUDGET_USD=3.00
LLM_PAID_MODELS_JSON=[]
LLM_PAID_STAGE_LIMITS_JSON='{"discovery":0.20,"mold":0.20,"planning":0.15,"building":0.80,"examining":0.45,"repair":1.20}'
LLM_MODEL_TOKEN_LIMITS_JSON='{"groq/openai/gpt-oss-120b":8000,"groq/openai/gpt-oss-20b":8000}'
```
These Groq token limits reflect the 8000 TPM errors observed on your account.
They are a conservative per-request input+maximum-output preflight, not a
complete rolling provider TPM counter. Update them if account limits change;
use {} to disable preflight. Preflight uses LiteLLM's estimated tokenizer and
does not silently truncate large files. Simple builder tasks have a 4096 output
cap; other tasks retain their existing output cap and full workspace context.

## When the tutor gives the paid provider
Keep paid credentials separate from the provider-default free credentials.
Put only the tutor's paid key in an environment variable with the prefix
LLM_PAID_ and suffix _KEY, e.g. LLM_PAID_TUTOR_KEY. Ensure Compose env_file
or environment passes it into the container. Do not commit it or put it
in the paid model list.

Set LLM_PAID_ENABLED=true and configure actual provider model identifiers
and verified maximum applicable uncached input and output prices in USD
per million tokens. The following is a **template**, not runnable model
configuration; replace each placeholder with the actual values. One paid
model entry is enough if the tutor offers only one model.

```dotenv
LLM_PAID_TUTOR_KEY=YOUR_TUTOR_KEY
LLM_PAID_ENABLED=true
LLM_PAID_MODELS_JSON='[{"model":"PROVIDER/ACTUAL_MODEL","tier":"premium","api_key_env":"LLM_PAID_TUTOR_KEY","input_usd_per_million":"ACTUAL_INPUT_PRICE","output_usd_per_million":"ACTUAL_OUTPUT_PRICE"}]'
```

For a custom OpenAI-compatible paid endpoint, add an HTTPS "api_base" property
to the entry and use its correct LiteLLM provider/model identifier. If offered,
add an economy entry to the same JSON list. The model IDs must be distinct.
Do not add paid models or paid keys to the legacy free fallback variables.
Declared paid models are excluded from ordinary candidate lists even if paid
mode is disabled. All undeclared legacy candidates are treated as non-budgeted;
use only genuinely free/independently authorized keys with them.

Paid routing is disabled for calls without an explicit pipeline stage.
Missing paid key skips that model. Invalid JSON/price configuration fails
closed at startup. The policy chooses free-first for simple tasks, economy-first
for hard builder tasks and examiner when available, and premium-first for
later difficult repairs or retries. Free candidates remain fallback options
even after paid budget exhaustion. Existing model cooldown and order retry
are retained. Paid calls get one attempt per model per generate() to bound
repeat spend. Each distinct call is reserved separately.

The default stage caps sum to $3 and reserve $1.20 for repairs (including the
previous emergency allowance). They are cumulative across orders/runs because
the tutor's budget scope is unconfirmed. Adjust deliberately if clarified.
The global limit always applies even if the optional stage limits map is {}.

## Deployment
Stop or wait for an actively running task to checkpoint before changing code.
If source is bind-mounted, environment changes need a container recreate.
If source is copied into the image, rebuild the harness once to include changes:
  docker compose up -d --build harness
For bind-mounted source and a changed .env:
  docker compose up -d --no-build harness
Do not remove the named data volume. No dependency or database migration
commands are required. The existing failed order is not automatically
requeued merely by installing this patch; do not start another graded run
until credentials and health have been checked.

## View paid spending (no external requests)
```bash
docker compose exec -T harness python - <<'PY'
import sqlite3
with sqlite3.connect("/data/state/harness.db") as conn:
    tables = conn.execute("SELECT name FROM sqlite_master WHERE name='llm_paid_usage'").fetchone()
    if not tables:
        print("Paid routing not initialized")
    else:
        for row in conn.execute("""
            SELECT stage, state, COUNT(*),
                   ROUND(SUM(COALESCE(charged_micro_usd,reserved_micro_usd))/1000000.0,6)
            FROM llm_paid_usage GROUP BY stage,state ORDER BY stage,state
        """):
            print(row)
        print("Total charged or reserved USD:", conn.execute("""
            SELECT ROUND(COALESCE(SUM(COALESCE(charged_micro_usd,reserved_micro_usd)),0)/1000000.0,6)
            FROM llm_paid_usage
        """).fetchone()[0])
PY
```

## Budget guarantees and limitations
The ledger reserves estimated charges atomically under SQLite BEGIN IMMEDIATE,
including concurrent workers. Actual token counts settle each successful
response against the configured conservative prices even if output validation
fails. It retains the full estimate on timeouts, missing metadata, errors or
interrupted calls; no automatic assumption that they were free. A restart
does not reset reservations. These may overstate consumption; reconcile with
provider billing before releasing them. A response whose actual cost exceeds
the estimate is recorded (never clamped), blocking future paid requests when
the limit is exceeded. Token estimation, provider-reported usage and user
prices are not an externally guaranteed invoice; require a provider-side hard
spend cap as well. This guard cannot protect use of the same API key outside
this harness or unauthorized extra provider charges. Never delete the ledger
to reset allowance. Unlisted legacy models are not metered by this paid ledger.

## Offline tests
```bash
python tests/resilience/test_paid_routing_offline.py
python tests/resilience/test_routing_offline.py
python tests/resilience/test_repair_loop_offline.py
```
The tests mock model and verification calls; they do not contact Sim Hours,
Gemini, Groq, OpenRouter, paid providers or GitHub. They test real SQLite
reservation logic, stage routing and retry-loop behavior, not real provider
billing or full end-to-end deployment.
