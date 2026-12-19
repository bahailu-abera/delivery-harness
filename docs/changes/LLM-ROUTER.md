# Independent LLM module

Install this ZIP in the existing delivery-harness repository root. It is based on
the last applied builder-preflight and budget-routing patches, not on a checked-out
copy of your local repo. Review the listed files. No pipeline, deployment,
repository, queue, checkpoint, agent prompts or verification files are replaced.

## Design
- llm/service.py: public model-independent generate(), budget, close().
- llm/registry.py: model registry and price/credential validation. One central
  LLM_FREE_MODELS environment variable; never routes Groq or free OpenRouter.
- llm/policy.py: task type, complexity and retries determine the candidate order;
  existing stage names map to generic tasks at the boundary.
- llm/router.py: LiteLLM provider execution, validation, fallback, bounded timeout
  and cooldown. Paid calls reserve a budget once per request; retries owned by
  the outer loop, not also by LiteLLM.
- llm/budget.py: persistent existing SQLite table, atomic reservations,
  weekly reset (Monday 03:00 EAT = Monday 00:00 UTC), no deletion of historical
  entries. Old unresolved reservations are still counted across weeks, deliberately
  conservative. Settled and uncertain rows within the current week are counted.
- llm/schemas.py and exceptions.py: shared usage metadata and errors.
- agents/llm.py, agents/routing_policy.py and infrastructure/llm_budget.py:
  compatibility adapters for existing code. Legacy model arguments do not decide
  which models execute. Old stage router may still report its legacy model label.
  New callers can import LLMService directly and omit the model name.

## Apply
1. Back up any modified files or commit your current work.
2. unzip -o ~/Downloads/harness-independent-llm.zip
3. Merge LLM-ROUTER.env.example into your existing .env, replacing duplicate names.
   Keep existing GEMINI_API_KEY, database, GitHub and Sim Hours config.
   Enter the tutor key locally, never paste it into chat or commit it. Verify
   the model identifiers and pricing permitted by that key; advertised prices
   may differ. The example uses the two Gemini models observed in your logs.
   Ensure Docker Compose passes LLM_FREE_MODELS and LLM_PAID_TUTOR_KEY via env_file
   or explicit environment variables. Remove Groq and free OpenRouter candidates;
   unused keys can be removed if nothing else needs them.
4. docker compose up -d --build harness
5. docker compose logs --tail 40 harness
   Expect both paid models listed. If paid=[] check the environment, not Sim Hours.
6. Offline tests (on host with Python 3.12+, pydantic and httpx):
   python3 tests/resilience/test_independent_llm_offline.py
   They replace only the routing-specific test coverage in spirit; older routing
   tests assert outdated Groq usage, old private attributes and old priorities.
   The archive leaves those older tests unchanged. Other pipeline regression
   tests have not been run against the actual local repository.
7. Optional real structured-output smoke test (charges the paid API, no Sim Hours):
   docker compose exec -T harness python - < scripts/smoke_independent_llm.py
   This checks the precise configured DeepSeek and Claude models. It fails if the
   result only succeeds on a fallback. Do not run it repeatedly without a reason.

## Budget
$2.70 global weekly cap under the tutor's $3 provider allowance; $0.30 external
headroom. Desired premium/economy allocation is advisory, not a fixed quota.
The registry accepts generic paid providers; every paid route needs explicit
credentials and prices. Keep the provider hard limit enabled. Local estimates,
provider token accounting and price margins are not an exact billed-cost guarantee.
Outside use of the key is not seen by the ledger. Existing weekly usage is
retained. Requests that time out or have missing usage retain reservations.
Never delete the database to reset spending. The estimate may reject expensive
requests before the actual provider would charge them; free models remain eligible.

## Policy
Simple generation/code: free first. Normal code/planning: economy first.
Critical specs, hard code, test generation and debugging: premium first.
Unknown tasks: free only. Free, paid economy and paid premium are interchangeable
fallbacks where eligible; no model name is needed by a new caller.

## Observability and limits
The logger now uses delivery_harness.llm.router. Follow with:
docker compose logs -f --since 2m harness 2>&1 | grep --line-buffered -E 'pipeline|llm.router|builder|preflight|order_manager|verification|deployment'

The offline tests do not prove that OpenRouter accepts the key or that a generated
product passes the release gate. The smoke test does not create a graded run. Only
start a graded attempt after the paid models and endpoint are healthy.
