# Claims and evidence

Claims distinguish implementation from observed execution. The grading source is the harness repository; manual product repairs are not autonomous evidence.

| Claim | Status and evidence |
|---|---|
| Harness can collect and persist discovery answers | Observed records: [conversations/index.json](conversations/index.json); linked per-order answers. |
| Harness records stage executions and failures | Observed: [ledger/stage-runs.json](ledger/stage-runs.json), [RESULTS.md](RESULTS.md). |
| Harness generated and retained product molds | Observed: [molds/index.json](molds/index.json). |
| Product repository management is implemented | Code: [repository.py](src/delivery_harness/infrastructure/repository.py), repository stage records and [ledger/products.json](ledger/products.json). Check remote commit/issue authors separately; this export does not authenticate remote identity. |
| Independent model routing and bounded paid budget are implemented | Code: [llm](src/delivery_harness/llm/), [configuration notes](docs/changes/LLM-ROUTER.md), [routing tests](tests/resilience/test_independent_llm_offline.py). No cost guarantee. |
| Builder checkpoints and preflight are implemented | Code: [builder](src/delivery_harness/agents/builder.py), [checkpoint](src/delivery_harness/infrastructure/build_checkpoint.py), [preflight](src/delivery_harness/infrastructure/builder_preflight.py). Execution outcomes: [ledger/stage-summary.json](ledger/stage-summary.json). |
| Verification runs independently and a release gate is implemented | [runner](src/delivery_harness/verification/runner.py), [gate](src/delivery_harness/verification/gate.py), [verification report summaries](ledger/verification-reports.json). Rejected candidates are not evidence of a successful release. |
| Deployment, delivery routing and version management are implemented | Code: [deployment](src/delivery_harness/infrastructure/deployment/), [runtime](src/delivery_harness/runtime/), [pipeline](src/delivery_harness/orchestration/pipeline.py). Actual status: [RELEASES.md](RELEASES.md) and [deliveries/records.json](deliveries/records.json). |
| Successful graded end-to-end release, delivery and change | Not claimed without verified release records and matching live delivery/change evidence. |

Evidence exported by [scripts/export_submission.py](scripts/export_submission.py). See [ledger/export-manifest.json](ledger/export-manifest.json) for scope and timestamp.


## Additional evidence and disclosed limitations

- Check-to-rule mappings and recorded verification outcomes:
  [ledger/check-coverage.json](ledger/check-coverage.json).
- Recorded commit metadata and associated stage routing:
  [ledger/repository-trace.json](ledger/repository-trace.json).
- Local Git author metadata is not independent proof of remote
  repository ownership or issue creation.
- Sim Hours connectivity interruptions and model availability
  affected pipeline completion.
- Startup and MCP integration preflight are distinct from
  independent business-rule verification.
- Some applications were manually corrected and published as
  diagnostic deployments without passing the independent gate.
  These are not claimed as autonomous verified releases.
- Successful automatic version change-over is not claimed
  without matching execution evidence.
- Recorded token usage and cost may be incomplete.
- External dashboard scores are not claimed unless their
  supporting evidence is included in the submission.
