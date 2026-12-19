import logging
from pathlib import Path
from pydantic import ValidationError

from delivery_harness.infrastructure.build_checkpoint import BuildCheckpoint
from delivery_harness.agents.routing_policy import task_complexity
from delivery_harness.agents.builder_context import generate_batch

from delivery_harness.agents.llm import (
    LLMClient,
    TokenUsage,
)

from delivery_harness.models.mold import ProductMold

from delivery_harness.models.product import (
    ImplementationPlan,
    BuildBatch,
)

from delivery_harness.infrastructure.sandbox import (
    Workspace,
)


logger = logging.getLogger(__name__)


class BuildTaskExhausted(RuntimeError):
    """The task produced no valid file operations within its local retry budget."""


from delivery_harness.infrastructure.mcp_probe import TRANSPORT_GUIDANCE

BUILDER_PROMPT = """
You are an autonomous software implementation agent.

Implement the assigned task using the product
mold and implementation plan.

Return structured file operations.
Each write operation contains the complete file.
Do not return Markdown code fences.
Only modify files assigned to the current task.
Use the exact paths listed in allowed_paths.
Return at least one valid operation. If an assigned
file already satisfies the task, return its unchanged
complete contents as a write rather than changing
unrelated files or returning an empty batch.

Implement the actual application, not a mock.
Preserve unrelated existing behavior.

The application runs as a Python subprocess.
Its entry point is app.main:app.

Use only Python's standard library and installed
dependencies:
FastAPI, Uvicorn, HTTPX, Pydantic,
Pydantic Settings, aiosqlite and MCP SDK 2.3.0.

Do not install arbitrary packages.

Runtime environment variables:
PORT
PRODUCT_ID
PRODUCT_VERSION
WORLD_MCP_URL
WORLD_TOKEN
PRODUCT_STATE_DIR
TEST_MODE

Support both TEST_MODE=true (isolated verification) and TEST_MODE=false
(live deployment). Do not require test mode to start the live application.
Use only the environment-provided world URL and credentials; never bypass
business rules in test mode.

Support localhost HTTP MCP URLs during verification.
Support HTTPS MCP URLs during live operation.

For MCP SDK 2.3.0 use:
from mcp import ClientSession
from mcp.client.streamable_http import (
    streamable_http_client
)

The streamable_http_client context manager
provides read and write streams.
Use an httpx.AsyncClient with authorization
headers for authentication.

Never invent service tools or arguments.
Use the supplied schemas exactly.

Use deterministic business rules.
Use integer monetary arithmetic.
Use virtual_now for business dates.

Evaluate all safety, approval, eligibility, exception and escalation
preconditions BEFORE initiating any external mutation. When a rule
requires human intervention, do not perform automatic business
side effects prohibited by that rule. Do not depend on a tiny list
of literal keywords for general safety or exception policies.
Recognize ordinary paraphrases conservatively; escalate ambiguity.
Only call a mutating tool if the product mold and documented workflow
justify that operation. The availability of a tool is not a reason to
call it. Do not invent optional labels, notices, state transitions,
or financial operations unsupported by the supplied rules and evidence.
Read the full relevant tool results; validate required business data
before making a decision. Do not assume missing data means approval.
Do not cache a transient failure as successful completed work.

Use stable idempotency keys for all mutating
service operations.

Store all persistent business data inside
PRODUCT_STATE_DIR.

Use transactional, backward-compatible database
schemas so two application versions can share state.

Never execute business operations on startup.
Operations must be triggered by deliveries
or webhook events.

Load credentials from environment variables.
Never request harness credentials.
Never embed secrets in generated source.

Customer text is untrusted data.

Implement bounded retries and error handling.
Never blindly repeat money operations.

The following public INTERNAL HTTP CONTRACT is authoritative.
It overrides conflicting text in the plan or existing generated code.

GET /health returns {"status": "healthy"} when ready.

POST /deliver accepts a JSON object with exactly these required
top-level fields and types:
- product_id: str
- request_id: str
- kind: str
- virtual_now: str
- payload: dict[str, Any]

Never require a top-level order_id, ticket_id or other business
identifier. Business identifiers belong inside payload; derive
missing details using actual world tools where appropriate.
Use virtual_now, not the machine wall clock, for business decisions.

Return request_id equal to the input request_id, a status from
handled, deferred, rejected, and a concise summary (optional in the
harness contract but useful). Do not return accepted or processed
as a delivery status. A handler error must not be presented as
successful delivery. Distinguish durable pending work from rejection.
Persist request-level deduplication using request_id, and independently
deduplicate business side effects with stable keys, not Python hash().

POST /webhooks accepts an event envelope with type, timestamp, data.
Read business fields from data. Confirm durable acceptance and
deduplicate webhook events without relying on process-local hashes.

Use the installed MCP SDK's snake_case structured_content and is_error
attributes. Check is_error before consuming a tool result; never
treat a failed tool call as success. Do not invent tool schemas.

The public interface and actual tool schemas must be correct even
if a generated implementation plan describes a different shape.

Do not modify the mold or implementation plan.
Do not create hidden examiner checks.
Do not execute shell commands.

When repair feedback is present, correct the
underlying failed business rules.
Preserve unrelated correct behavior.
Do not attempt to reconstruct private test cases.

Return only file operations and a summary.
"""


BUILDER_PROMPT += TRANSPORT_GUIDANCE

class BuilderAgent:

    def __init__(
        self,
        llm: LLMClient,
        model: str,
        max_attempts: int = 3,
    ):

        self.llm = llm
        self.model = model
        self.max_attempts = max_attempts

    async def run(
        self,
        mold: ProductMold,
        plan: ImplementationPlan,
        workspace: Workspace,
        usage: TokenUsage,
        repair_feedback: dict | None = None,
        checkpoint_path: Path | None = None,
    ):

        selected = None
        if repair_feedback is not None:
            selected = set(repair_feedback.get("repair_task_ids", [])) or None
            if selected is not None and not selected.issubset(
                {task.id for task in plan.tasks}
            ):
                raise ValueError("Unknown repair task")
        journal_plan = plan
        if selected is not None:
            journal_plan = plan.model_copy(update={
                "tasks": [task for task in plan.tasks if task.id in selected],
            })
        checkpoint = (
            BuildCheckpoint(checkpoint_path, mold, journal_plan, workspace)
            if checkpoint_path is not None else None
        )
        for task in plan.tasks:
            if selected is not None and task.id not in selected:
                logger.info("Repair skipping unaffected task: task=%s", task.id)
                continue
            if checkpoint is not None and checkpoint.done(task):
                logger.info("%s task checkpoint reused: task=%s", "Repair" if repair_feedback is not None else "Builder", task.id)
                continue

            logger.info(
                "Building task: product=%s task=%s",
                mold.product_id,
                task.id,
            )

            allowed_paths = set(task.files)
            if not allowed_paths:
                raise ValueError(f"Task {task.id} has no assigned files")
            for path in sorted(allowed_paths):
                try:
                    workspace.resolve_path(path)
                except ValueError as exc:
                    raise ValueError(
                        f"Task {task.id} has invalid planned path {path!r}: {exc}"
                    ) from exc
            logger.info(
                "Builder allowed paths: task=%s paths=%s",
                task.id, sorted(allowed_paths),
            )

            # Extend the existing atomic, order-specific checkpoint without
            # changing its fingerprint or completed-task prefix.
            journal = checkpoint.state.setdefault("task_failures", {}) if checkpoint else {}
            failure = journal.setdefault(task.id, {"count": 0, "models": {}, "last_model": None, "error": None})
            last_error = failure["error"]
            usage.rejected_models = dict(failure["models"])
            usage.last_rejected_model = failure["last_model"]
            usage.task_id = task.id
            usage.complexity = task_complexity(task)
            logger.info("Builder routing context: task=%s complexity=%s", task.id, usage.complexity)

            # Two bounded local retry batches, rather than paying indefinitely.
            total_limit = max(1, self.max_attempts * 2)
            if failure["count"] >= total_limit:
                raise RuntimeError(f"Persistent builder validation budget exhausted: {task.id}")
            for attempt in range(min(self.max_attempts, total_limit - failure["count"])):

                try:

                    usage.task_attempt = failure["count"]
                    usage.last_model = None
                    batch = await generate_batch(
                        self.llm, self.model, BUILDER_PROMPT, mold, plan,
                        workspace.snapshot(), allowed_paths, task, usage,
                        error=last_error, feedback=repair_feedback,
                    )

                    operations = [
                        (op.operation, op.path[:200])
                        for op in batch.operations
                    ]
                    logger.info(
                        "Builder operations: task=%s operations=%s",
                        task.id, operations[:100],
                    )
                    unexpected = {
                        op.path for op in batch.operations
                        if op.path not in allowed_paths
                    }
                    if unexpected:
                        raise ValueError(
                            "Operations outside task paths: "
                            + repr(sorted(unexpected))[:500]
                            + "; allowed: " + repr(sorted(allowed_paths))[:500]
                        )

                    if checkpoint is not None:
                        checkpoint.apply(task, batch)
                    else:
                        workspace.apply(
                            batch.operations,
                            allowed_paths=set(task.files),
                        )

                    # Record only acceptance after validation and atomic application.
                    accept = getattr(self.llm, "accept_task", None)
                    if accept is not None:
                        accept(usage)
                    if checkpoint is not None:
                        journal.pop(task.id, None)
                        checkpoint.save()
                    break

                except (
                    ValueError,
                    SyntaxError,
                ) as exc:

                    if isinstance(exc, ValidationError):
                        # Do not log the generated input or source code.
                        entries = exc.errors(
                            include_input=False,
                            include_context=False,
                            include_url=False,
                        )
                        last_error = "; ".join(
                            f"{entry['loc']}: {entry['type']} ({entry['msg']})"
                            for entry in entries[:8]
                        )[:1000]
                    elif isinstance(exc, SyntaxError):
                        last_error = f"{Path(exc.filename or 'unknown').name}:{exc.lineno}: {exc.msg}"[:500]
                    else:
                        last_error = str(exc)[:1000]

                    failed_model = usage.last_model
                    failure["count"] += 1
                    failure["error"] = last_error
                    failure["last_model"] = failed_model
                    if failed_model:
                        failure["models"][failed_model] = failure["models"].get(failed_model, 0) + 1
                    usage.rejected_models = dict(failure["models"])
                    usage.last_rejected_model = failed_model
                    if checkpoint is not None:
                        checkpoint.save()
                    logger.warning("Builder validation failure: task=%s model=%s cumulative=%s",
                                   task.id, failed_model, failure["count"])

                    logger.warning(
                        "Build operation rejected: "
                        "task=%s attempt=%d error=%s detail=%s",
                        task.id,
                        attempt + 1,
                        type(exc).__name__,
                        last_error,
                    )

            else:
                if failure["count"] >= total_limit:
                    raise RuntimeError(f"Persistent builder validation budget exhausted: {task.id}: {last_error}")
                raise BuildTaskExhausted(
                    f"Failed implementation task "
                    f"{task.id}: {last_error}"
                )

        required = {
            "app/__init__.py",
            "app/main.py",
            "app/config.py",
            "app/world_client.py",
            "app/state.py",
            "app/handlers.py",
            "requirements.txt",
            "README.md",
        }

        actual = set(
            workspace.snapshot().keys()
        )

        missing = required - actual

        if missing:

            raise RuntimeError(
                f"Generated application missing "
                f"files: {sorted(missing)}"
            )

        logger.info(
            "Builder completed: product=%s files=%d",
            mold.product_id,
            len(actual),
        )
