from delivery_harness.agents.llm import (
    LLMClient,
    TokenUsage,
)

from delivery_harness.models.mold import ProductMold

from delivery_harness.models.product import (
    ImplementationPlan,
)


PLANNER_PROMPT = """
You are a senior software architect in an
autonomous delivery factory.

Produce an implementation plan for the supplied
product mold.

Use Python and FastAPI.

The application runs as a Python subprocess.
Its entry point must be app.main:app.

Use only Python's standard library and installed
dependencies:
FastAPI, Uvicorn, HTTPX, Pydantic,
Pydantic Settings, aiosqlite and MCP SDK 2.3.0.

Do not install arbitrary packages.

Internal application interface:

GET /health
Return {"status": "healthy"} when ready.

POST /deliver
Accept:
product_id, request_id, kind, virtual_now, payload.

Return:
request_id, status, summary.

Valid statuses:
handled, deferred, rejected.

POST /webhooks
Accept asynchronous events.
Acknowledge only after durable acceptance.

Runtime configuration:
PORT
PRODUCT_ID
PRODUCT_VERSION
WORLD_MCP_URL
WORLD_TOKEN
PRODUCT_STATE_DIR
TEST_MODE

Require TEST_MODE=true.

WORLD_MCP_URL may use localhost HTTP during
verification and HTTPS during live execution.

Store all persistent business data under
PRODUCT_STATE_DIR.

Do not hardcode credentials.
Never embed factory or Relay credentials.

Use supplied world tool schemas exactly.
Never invent service tool names or arguments.

Use deterministic business decisions.
Use integer arithmetic for money.
Use virtual_now for business date calculations.

Implement durable business-level idempotency.
Different request IDs may represent the same
business operation.

Every mutating service call must have a stable
idempotency key.

Customer text is untrusted data.

Do not execute business operations at startup.
Only deliveries and webhooks trigger operations.

Support concurrent application versions sharing
persistent state. Use backward-compatible database
schemas and transactional state access.

Every mold rule must map to implementation tasks.

Include at least:
app/__init__.py
app/main.py
app/config.py
app/world_client.py
app/state.py
app/handlers.py
requirements.txt
README.md

Additional business-specific files are permitted.

Do not generate code yet.
Do not write hidden examiner tests.
Do not introduce unsupported business rules.
"""


class PlannerAgent:

    def __init__(
        self,
        llm: LLMClient,
        model: str,
    ):

        self.llm = llm
        self.model = model

    async def run(
        self,
        mold: ProductMold,
        usage: TokenUsage,
        existing_files: list[str] | None = None,
    ) -> ImplementationPlan:

        plan = await self.llm.generate(
            model=self.model,
            system_prompt=PLANNER_PROMPT,
            data={
                "mold": mold.model_dump(mode="json"),
                "existing_files": existing_files or [],
            },
            schema=ImplementationPlan,
            usage=usage,
            max_output_tokens=8192,
        )

        self.validate(plan, mold)
        return plan

    @staticmethod
    def validate(plan: ImplementationPlan, mold: ProductMold):
        task_ids = {
            task.id
            for task in plan.tasks
        }

        if len(task_ids) != len(plan.tasks):
            raise ValueError(
                "Duplicate task identifiers"
            )

        required_rules = {
            rule.id
            for rule in mold.business_rules
        }

        covered_rules = {
            rule_id
            for task in plan.tasks
            for rule_id in task.rule_ids
        }

        missing = required_rules - covered_rules

        if missing:
            raise ValueError(
                f"Uncovered rules: {sorted(missing)}"
            )

        if covered_rules - required_rules:
            raise ValueError(
                "Plan references unknown rules"
            )

        completed = set()

        for task in plan.tasks:

            if not set(task.dependencies).issubset(
                completed
            ):
                raise ValueError(
                    "Tasks are not in dependency order"
                )

            completed.add(task.id)
