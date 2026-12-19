# Discovery handoffs and stage model affinity

Requires the previously installed harness-independent-llm.zip and the
discovery policy-response fix. Only two production files are replaced:
agents/discovery.py and llm/router.py. No database schema, credentials,
pipeline, builder, examiner or deployment changes.

- Stable system prompt instructs every model (including fallback) to inspect
  all previous interviews, avoid semantic duplicates, honor the remaining
  interview allowance, and stop as soon as material requirements are grounded.
- Existing interview persistence and evidence gate are preserved. Normalized
  exact duplicate questions to the same persona are skipped. Semantic
  deduplication is model-guided, not a guaranteed classifier.
- Reconstruct repeated-reply counts from saved interviews after restart.
- One deliberate premium-first policy escalation on a stalled round or final
  assessment; after two consecutive stalls, or when the budget is exhausted,
  perform assessment only and fail honestly if material gaps remain. The
  premium route still respects availability and budget.
- Last schema-valid successful model remembered in process memory for a given
  run/order/stage/task type/complexity/candidate policy. This avoids jumping
  back to recovered Gemini during the same discovery, while retaining
  deliberate routing tier changes for different kinds of builder tasks.
  Affinity is bounded and lost on restart; interview history is not.
  It improves opportunity for provider prefix reuse but does not enable or
  guarantee prompt caching, cache hits, or price discounts.
- The existing 60-question maximum (or lower configured cap) is local interview
  accounting; it does not represent a guaranteed platform-wide tool budget.
  A remote call that executes but loses its response may still be unrecorded.

## Install only after the active graded run ends

Back up or commit your local source first. From repo root:

    unzip -o ~/Downloads/harness-discovery-affinity.zip
    python3 tests/resilience/test_discovery_affinity_offline.py
    docker compose up -d --build harness

The test requires Python 3.12+, pydantic and httpx. The test mocks LiteLLM
and discovery model/database collaborators; it exercises actual routing,
discovery loop and SQLite budget logic without network or Sim Hours calls.
13 tests passed in an overlay of our previous source files. Your complete
local repository and real provider cache behavior have not been tested.

Watch for:
    docker compose logs -f --since 2m harness 2>&1 | grep --line-buffered -E 'Discovery|LLM affinity|LLM routing|LLM request|Pipeline'
