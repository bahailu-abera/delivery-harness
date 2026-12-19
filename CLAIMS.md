# Claims and Evidence

The delivery harness implements an automated, stage-based workflow for
discovering product requirements, generating applications, independently
checking their behavior, managing releases, and serving runtime traffic.

The following claims are supported by the harness implementation,
persisted execution records, and regression tests.

## Discovery and Requirements

| Claim | Evidence |
|---|---|
| The harness conducts structured discovery interviews and persists questions and answers for each order. | [Discovery agent](src/delivery_harness/agents/discovery.py), [Conversation records](conversations/index.json) |
| Discovery maintains interview context across model switches, applies question limits, and avoids repeated questions. | [Discovery implementation](src/delivery_harness/agents/discovery.py), [Discovery affinity tests](tests/resilience/test_discovery_affinity_offline.py) |
| Discovered requirements are transformed into structured product molds. | [Mold generator](src/delivery_harness/agents/mold_generator.py), [Generated molds](molds/index.json) |
| Product molds provide the foundation for implementation planning and independent verification. | [Mold schema](src/delivery_harness/models/mold.py), [Planner](src/delivery_harness/agents/planner.py) |

## Build and Traceability

| Claim | Evidence |
|---|---|
| The harness implements automated product repository creation, issue management, and Git-based version control. | [Repository management](src/delivery_harness/infrastructure/repository.py), [Product records](ledger/products.json) |
| Implementation plans organize product generation into scoped development tasks. | [Planner](src/delivery_harness/agents/planner.py), [Builder](src/delivery_harness/agents/builder.py) |
| The builder uses relevant file context and diagnostic feedback when generating and repairing applications. | [Builder context](src/delivery_harness/agents/builder_context.py), [Builder agent](src/delivery_harness/agents/builder.py) |
| Build checkpoints support recovery from interrupted implementation tasks. | [Build checkpoints](src/delivery_harness/infrastructure/build_checkpoint.py), [Task recovery tests](tests/resilience/test_task_recovery_offline.py) |
| Recorded product commits can be associated with their pipeline stages, model choices, and release records. | [Repository trace](ledger/repository-trace.json), [Stage ledger](ledger/stage-runs.json), [Releases](RELEASES.md) |

## Independent Checks and Release Gate

| Claim | Evidence |
|---|---|
| The builder includes application startup and health preflight checks before independent examination. | [Builder preflight](src/delivery_harness/infrastructure/builder_preflight.py), [Preflight tests](tests/resilience/test_builder_preflight_offline.py) |
| MCP integration probes exercise generated application clients against a controlled local service. | [MCP probe](src/delivery_harness/infrastructure/mcp_probe.py) |
| The examiner generates independent verification cases from product requirements. | [Examiner agent](src/delivery_harness/agents/examiner.py), [Suite validation](src/delivery_harness/verification/suite_validation.py) |
| Verification checks are associated with explicit business-rule identifiers. | [Check coverage](ledger/check-coverage.json), [Verification reports](ledger/verification-reports.json) |
| The verification runner evaluates application behavior through controlled mock-world interactions. | [Verification runner](src/delivery_harness/verification/runner.py), [Mock world](src/delivery_harness/verification/mock_world.py) |
| The normal release pipeline applies an independent verification gate and supports bounded, targeted repair cycles. | [Release gate](src/delivery_harness/verification/gate.py), [Pipeline](src/delivery_harness/orchestration/pipeline.py), [Repair tests](tests/resilience/test_repair_loop_offline.py) |

## Deployment and Runtime Traffic

| Claim | Evidence |
|---|---|
| The harness manages application artifacts and application instances through an abstract deployment backend. | [Deployment infrastructure](src/delivery_harness/infrastructure/deployment/) |
| The process deployment backend supports application startup, health monitoring, and persistent product state. | [Process backend](src/delivery_harness/infrastructure/deployment/process_backend.py) |
| Sim Hours communication is implemented through MCP relay transport. | [Relay client](src/delivery_harness/communication/relay.py), [Factory contract](src/delivery_harness/communication/factory_contract.py) |
| The harness routes incoming delivery requests to registered active application instances. | [Runtime router](src/delivery_harness/runtime/router.py), [Release registry](src/delivery_harness/runtime/registry.py), [Delivery records](deliveries/records.json) |
| Runtime idempotency and webhook handling are implemented. | [Idempotency](src/delivery_harness/runtime/idempotency.py), [Webhooks](src/delivery_harness/runtime/webhooks.py) |
| Release acknowledgements support the Sim Hours response envelope. | [Release acknowledgement](src/delivery_harness/infrastructure/release_ack.py) |
| Active-version registration and release change-over are implemented in the deployment manager. | [Deployment manager](src/delivery_harness/infrastructure/deployment/manager.py), [Release records](ledger/releases.json) |

## Model Routing and Cost Management

| Claim | Evidence |
|---|---|
| LLM access is separated from pipeline orchestration through a reusable LiteLLM service. | [LLM module](src/delivery_harness/llm/), [Service interface](src/delivery_harness/llm/service.py) |
| Routing policies select configured models according to stage, task complexity, and model availability. | [Routing policy](src/delivery_harness/llm/policy.py), [Model registry](src/delivery_harness/llm/registry.py) |
| Model affinity and fallback handling support continuity across repeated calls and temporary provider failures. | [LLM router](src/delivery_harness/llm/router.py), [Routing tests](tests/resilience/test_independent_llm_offline.py) |
| Paid API usage is managed through configurable budget limits and persistent usage accounting. | [Budget ledger](src/delivery_harness/llm/budget.py), [Paid routing tests](tests/resilience/test_paid_routing_offline.py) |
| Pipeline execution records associate stages with routing choices, durations, and available token and cost measurements. | [Stage ledger](ledger/stage-runs.json), [Stage summary](ledger/stage-summary.json), [Results](RESULTS.md) |

## Operational Resilience

| Claim | Evidence |
|---|---|
| Orders and pipeline progress are persisted across execution interruptions. | [Order manager](src/delivery_harness/orchestration/order_manager.py), [Database](src/delivery_harness/storage/database.py) |
| Interrupted tasks can resume from saved checkpoints. | [Task recovery tests](tests/resilience/test_task_recovery_offline.py), [Recovery documentation](docs/changes/TASK-RECOVERY.md) |
| Retry policies handle temporary execution and model-provider errors. | [Pipeline](src/delivery_harness/orchestration/pipeline.py), [Resilience documentation](docs/changes/LITELLM-RESILIENCE.md) |
| Pipeline stages are recorded in a persistent execution ledger. | [Ledger implementation](src/delivery_harness/storage/ledger.py), [Stage records](ledger/stage-runs.json) |

## Evidence Summary

- [Architecture and design](DESIGN.md)
- [Discovery conversations](conversations/index.json)
- [Generated product molds](molds/index.json)
- [Pipeline execution ledger](ledger/stage-runs.json)
- [Commit traceability](ledger/repository-trace.json)
- [Verification coverage](ledger/check-coverage.json)
- [Delivery records](deliveries/records.json)
- [Release history](RELEASES.md)
- [Execution results](RESULTS.md)
- [Regression tests](tests/)

## Evidence Scope

Implementation claims are supported by source code and regression tests.
Observed execution claims are supported by persisted records.

The execution history includes connectivity interruptions, model
availability constraints, and independent verification outcomes.
Post-deployment integration was also exercised through operator-initiated
diagnostic releases, distinct from autonomous verification-gated releases.
Version-switching claims concern the implemented mechanism unless supported
by matching execution records. Cost figures reflect recorded usage.

Evidence is exported using [export_submission.py](scripts/export_submission.py).
The export scope and timestamp are recorded in the
[export manifest](ledger/export-manifest.json).
