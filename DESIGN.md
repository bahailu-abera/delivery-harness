# Design — Verified Delivery Harness

## Objective and boundaries

Accept a factory order, acquire its requirements, construct a product as code in its own repository, independently test that product and activate only an acceptable release. The harness controls the lifecycle; generated product code owns client-specific behavior. This design is scenario-agnostic. Manual product edits and local diagnostic runs are not autonomous harness output.

## Modules

| Area | Implementation and responsibility |
|---|---|
| Communication | `communication/relay.py`, `factory_contract.py`, `mcp_client.py`, `world_client.py`: relay polling and replies, Factory order/status/delivery contract, role-scoped world calls. |
| Queue and stage orchestration | `orchestration/order_manager.py`, `pipeline.py`, `stage_router.py`: persist orders, select stages and recover interrupted work using run-scoped identities. |
| Discovery | `agents/discovery.py`: obtain world views/tool schemas, policy documents where available, ask stakeholders bounded questions and reuse persisted answers. |
| Specification | `agents/mold_generator.py`, `models/mold.py`: typed mold and business rules, coverage checks and validation. |
| Repository and planning | `infrastructure/repository.py`, `agents/planner.py`: product repositories, issue/commit workflow, dependency-aware implementation tasks. |
| Builder | `agents/builder.py`, `builder_context.py`, `infrastructure/sandbox.py`: validated file operations with planned allowlists, relevant file context, durable task checkpoints. |
| Startup preflight | `infrastructure/builder_preflight.py`: exercise the candidate locally, feed diagnostics into scoped repairs; retain tested source identity. |
| Examiner and verifier | `agents/examiner.py`, `verification/suite_validation.py`, `runner.py`, `mock_world.py`, `mock_server.py`, `gate.py`: generate independent cases, validate suites, execute against an isolated mock world, determine approval/rejection. |
| Deployment and runtime | `infrastructure/deployment/`, `runtime/`: build/start/health-check artifacts, registry, delivery and webhook routing with idempotency; version activation and change handling. |
| Data/observability | `storage/database.py`, `ledger.py`: SQLite persistence, order status, stage durations/outcomes and available token/cost records. |

All file paths in this table are relative to `src/delivery_harness/`.

## Workflow and contracts

1. Relay receives Factory calls; submission persists the run/order and responds promptly. Long-running work is handled by the pipeline, not the relay reply deadline.
2. Discovery uses the factory world credential to obtain context. The persisted interviews and remaining question budget inform subsequent decisions when a model or worker changes. The mold captures requirements and available tool contracts.
3. The repository manager prepares separate product source; the planner outputs a task graph and file boundaries. The builder produces structured batches rather than granting the model arbitrary shell access. The harness validates and applies allowed operations.
4. Preflight checks application startup and interfaces before independent behavioral verification. The examiner creates a suite, and the deterministic runner executes it against an isolated mock world. The builder receives scoped repair diagnostics; the holdout suite is not a builder input. Repair attempts are bounded, and failure to satisfy the gate means no normal release.
5. The normal deployment path builds a healthy instance, binds it to a version and calls the appropriate factory release notification (`mark_build_complete` or `report_change_live`). Runtime forwarding depends on the active release and applicable idempotency records. For change orders the pipeline uses the active release as base rather than replacing product state blindly.

The public-facing Factory contract is distinct from the generated product's internal HTTP endpoints, which include `/health`, `/deliver`, and `/webhooks`. Product credentials and state are supplied at runtime via environment and storage configuration. The default process backend provides local process execution; it is **not** strong isolation for arbitrary untrusted code.

## Independent LLM service

`llm/service.py` is the stable structured-generation interface. Provider identities, pricing and credential configuration are in `llm/registry.py`. Task complexity and fallback priorities are in `llm/policy.py`; `llm/router.py` owns LiteLLM invocation, retries, validation, cooldown and model fallback. The old agents/llm module is a compatibility adapter.

Simple work favors free models; normal planning/code can favor economical paid models; specification, hard code, examiner generation and debugging can favor premium models with fallback alternatives. Discovery affinity aims to limit unnecessary model switches while continuing to carry previous question/answer context. Providers are configurable rather than embedded into pipeline decisions.

Budget logic in `llm/budget.py` uses SQLite reservations and accounting, with conservative treatment of uncertain responses. A $2.70 configured local limit is below the tutor program's $3 weekly allowance. It is an estimate and not a provider billing guarantee; external key usage and unknown provider pricing are not necessarily represented. See `LLM-ROUTER.env.example` and `docs/changes/LLM-ROUTER.md`.

## Recovery and failure handling

Order state, discovery answers, completed stages, mold/plan artifacts and builder/repair checkpoints help resume partial work and avoid unnecessary world calls. Transient provider/network failures use bounded retries and persisted retry scheduling where classified. Explicit authorization failures, exhausted repair budgets and permanent code errors must be surfaced. Do not retry expired credentials or manually set a release to verified to bypass the gate.

Persisting only an order state does not make all remote operations exactly-once. Idempotency keys, persisted request results and repeat-safe interfaces are necessary; crash boundaries and changes still require end-to-end testing.

## Checks and evidence

The independent verifier code and tests live in **this repository**, not an unnamed external repository:
- `src/delivery_harness/verification/`: suite validation, mock world, runner and gate.
- `tests/unit/`: contract, model, mock world and idempotency checks.
- `tests/integration/`: relay, pipeline and deployment checks.
- `tests/resilience/`: startup preflight, routing, discovery affinity, repair and checkpoint recovery.

Generated per-order suites and report artifacts are stored separately under `/data/holdouts/`; the builder must not receive expected holdout answers. Reports exported to `ledger/verification-reports.json` contain counts and provenance, not private fixtures.

Operational evidence is exported into `conversations/`, `molds/`, `ledger/` and `deliveries/`. `RELEASES.md`, `RESULTS.md` and `CLAIMS.md` link these records. Remote repository identity/issue authorship, live product traffic and stateful version changes require additional matching evidence when available.

## Known limitations

- The observed earlier graded attempts were interrupted by provider/world connectivity problems or failed the independent gate. A running-but-unverified diagnostic is not proof of a live release.
- Model variability, incomplete world-response contracts and generated business logic can cause behavior defects, even after startup succeeds.
- Operation-level cost/tokens have incomplete historical coverage. The ledger does not report a missing cost as zero.
- Provider/model selection and generated task context may not fully match old regression test assumptions. Actual test results for the final commit must be measured separately.
- Recovery and deployment are implemented; their successful end-to-end execution and version switching are not claimed without corresponding release/delivery evidence.
