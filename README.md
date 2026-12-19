# Verified Delivery Harness

A Python orchestration service that receives Factory orders from Sim Hours, discovers requirements, constructs a product specification (mold), builds a separate product repository, checks candidate releases and routes runtime traffic. The goal is reusable delivery infrastructure rather than a single scenario-specific application.

## System overview

```text
Sim Hours Factory relay
        |
        v
Contract handler -> durable order queue (SQLite)
        |
        v
Discovery -> Mold -> Repository -> Plan -> Builder -> Startup preflight
        |                                                   |
        |                         Examiner -> Independent verification
        |                                                   |
        |                                      failed -> targeted repair
        |                                                   |
        |                                          passed -> release gate
        |                                                   |
        +---------------------------------- deployment -> runtime registry
                                                            |
                                                deliver / webhook routing
```

The release gate is intended to keep failed candidates from normal activation. A startup preflight is not independent behavioral verification. See [DESIGN.md](DESIGN.md) for interfaces and limitations, and [RESULTS.md](RESULTS.md) for measured results.

## Getting started

Requirements: Docker with Compose, a Sim Hours Factory endpoint/relay credential, GitHub credentials with permission to create and update separate product repositories, and configured model-provider credentials. Python 3.12 is used by the harness image.

1. Copy `.env.example` to `.env` on first setup. Merge the settings in `LLM-ROUTER.env.example` for the current independent model router. Do not commit secrets.
2. Configure endpoint credentials using the Sim Hours endpoint instructions. Configure the repository identity and provider keys locally. Ensure provider model IDs, prices and permissions match the supplied credentials.
3. Start the service only for an authorized current run.

```bash
docker compose up -d --build harness
docker compose logs --tail 50 -f harness
```

With a connected endpoint, start a Sim Hours run from the platform. The harness receives the order and run-scoped world credentials through the relay. Do not fabricate order tokens or reuse credentials after expiry.

Stop the service when the run ends:

```bash
docker compose stop harness
```

Persisted orders, discovery records, candidate checkpoints and execution data live under the mounted `/data` directory. Avoid deleting volumes during recovery. Read the order state and world expiry before deciding whether to resume. Recovering an order must not override the release gate or fabricate successful deployment.

## Tests

Checked-in checks are under `tests/unit`, `tests/integration`, and `tests/resilience`. The independent verification runner and mock world are in `src/delivery_harness/verification`. This is the harness repository that contains the checks; generated per-order suites are stored privately under `/data/holdouts`, separate from builder source.

For local offline checks, create an isolated Python 3.12 environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
PYTHONPATH=src python -m pytest -q tests/unit tests/resilience
```

The command is a test instruction, not a claim these tests pass at the final commit. Earlier routing tests may target superseded private APIs; inspect failures rather than discounting them. Review integration tests and their environment requirements before running them, especially tests using remote credentials. An opt-in script for live model calls is `scripts/smoke_independent_llm.py` and can incur API charges.

## Submission evidence

- [Design](DESIGN.md)
- [Discovery conversations](conversations/index.json)
- [Molds](molds/index.json)
- [Stage ledger](ledger/stage-runs.json)
- [Delivery records](deliveries/records.json)
- [Releases](RELEASES.md)
- [Results](RESULTS.md)
- [Claims](CLAIMS.md)

The records are exported from the actual local persistent database by `scripts/export_submission.py`. The export omits raw world credentials and private holdout fixtures. Review exported files for secrets and customer data before committing. A candidate, a local diagnostic or a passed endpoint contract check is not proof of a successful graded product release. Failed runs are retained in the evidence.

See `docs/changes/` for development notes; those historical notes describe incremental revisions and should not be treated as the current setup instructions.
