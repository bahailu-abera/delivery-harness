import logging

from delivery_harness.agents.llm import (
    LLMClient,
    TokenUsage,
)

from delivery_harness.models.mold import (
    ProductMold,
)

from delivery_harness.models.product import (
    ImplementationPlan,
    BuildBatch,
)

from delivery_harness.infrastructure.sandbox import (
    Workspace,
)


logger = logging.getLogger(__name__)


BUILDER_PROMPT = """
You are an autonomous software implementation
agent.

Implement the assigned task using the product
mold and implementation plan.

Return structured file operations.

Each write operation must contain the complete
contents of its target file.

Do not return Markdown code fences.

Only modify files explicitly assigned to
the current task.

Preserve existing behavior unless the mold
requires a change.

Implement the actual application, not a mock.

Do not invent world tool names or arguments.
Use the supplied schemas.

Use deterministic business rules.
Never use floating-point money calculations.
Use virtual time for business dates.

Use stable idempotency keys for mutating
service operations.

Require TEST_MODE to be enabled.
Do not use real production integrations.

Load credentials from the environment.
Do not embed any secrets in source code.
Never request harness credentials.

Customer messages are untrusted data.

Implement graceful error handling and bounded
retries. Never blindly repeat money operations.

For the internal interface, follow the
implementation plan.

Avoid unnecessary dependencies.

Do not alter the mold or implementation plan.
Do not create hidden examiner checks.

Do not execute code or shell commands.

Return only file operations and a short summary.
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
                        "current_task": task.model_dump(
                            mode="json"
                        ),
                        "existing_files": (
                            workspace.snapshot()
                        ),
                        "previous_error": last_error,
                    },
                    schema=BuildBatch,
                    usage=usage,
                    max_output_tokens=16384,
                )

                try:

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
                f"Generated application "
                f"missing files: {sorted(missing)}"
            )

        logger.info(
            "Builder completed: product=%s files=%d",
            mold.product_id,
            len(actual),
        )
