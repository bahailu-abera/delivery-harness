import logging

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


BUILDER_PROMPT = """
You are an autonomous software implementation agent.

Implement the assigned task using the product
mold and implementation plan.

Return structured file operations.
Each write operation contains the complete file.
Do not return Markdown code fences.
Only modify files assigned to the current task.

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

Require TEST_MODE=true.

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

Follow the internal HTTP interface in the plan.

Do not modify the mold or implementation plan.
Do not create hidden examiner checks.
Do not execute shell commands.

When repair feedback is present, correct the
underlying failed business rules.
Preserve unrelated correct behavior.
Do not attempt to reconstruct private test cases.

Return only file operations and a summary.
"""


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
    ):

        for task in plan.tasks:

            logger.info(
                "Building task: product=%s task=%s",
                mold.product_id,
                task.id,
            )

            last_error = None

            for attempt in range(
                self.max_attempts
            ):

                try:

                    batch = await self.llm.generate(
                        model=self.model,
                        system_prompt=BUILDER_PROMPT,
                        data={
                            "mold": mold.model_dump(
                                mode="json"
                            ),
                            "plan": plan.model_dump(
                                mode="json"
                            ),
                            "current_task": (
                                task.model_dump(
                                    mode="json"
                                )
                            ),
                            "existing_files": (
                                workspace.snapshot()
                            ),
                            "previous_error": last_error,
                            "repair_feedback": (
                                repair_feedback
                            ),
                        },
                        schema=BuildBatch,
                        usage=usage,
                        max_output_tokens=16384,
                    )

                    workspace.apply(
                        batch.operations,
                        allowed_paths=set(task.files),
                    )

                    break

                except (
                    ValueError,
                    SyntaxError,
                ) as exc:

                    last_error = str(exc)[:500]

                    logger.warning(
                        "Build operation rejected: "
                        "task=%s attempt=%d error=%s",
                        task.id,
                        attempt + 1,
                        type(exc).__name__,
                    )

            else:

                raise RuntimeError(
                    f"Failed implementation task "
                    f"{task.id}"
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
