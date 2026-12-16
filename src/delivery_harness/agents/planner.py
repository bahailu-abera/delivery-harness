from pydantic import BaseModel

from delivery_harness.agents.llm import (
    LLMClient,
    TokenUsage,
)

from delivery_harness.models.mold import ProductMold



class PlannedFile(BaseModel):
    path: str
    purpose: str
    requirements: list[str]
    dependencies: list[str]


class ImplementationPlan(BaseModel):
    architecture: str
    components: list[str]
    data_model: list[str]
    workflows: list[str]
    files: list[PlannedFile]
    risks: list[str]


PLANNER_PROMPT = """
You are a senior software architect.

Create an implementation plan from the supplied mold.

The product uses:
- Python 3.12
- FastAPI
- SQLite for persistent business state
- MCP for external service integration

The harness provides:
- app/main.py: HTTP endpoints and request validation
- app/world_client.py: external service communication
- app/config.py: environment configuration

You must plan:
- app/handlers.py
- app/state.py
- Additional Python modules under app/ when necessary

The handlers module must expose:
async def handle_delivery(request: dict) -> dict
async def handle_webhook(event: dict) -> dict

The world client exposes:
async def call_tool(name: str, arguments: dict) -> object

The delivery result must contain:
- request_id
- status: handled, deferred, or rejected
- summary: at most 2000 characters

The outer harness adds served_by_version.

Requirements:
- Cover every business rule in the mold.
- Use deterministic logic for financial decisions.
- Use virtual time for business date calculations.
- Maintain persistent business-level idempotency.
- Handle approvals and asynchronous events.
- Handle duplicated and reordered events.
- Specify safe retry behavior.
- Treat customer text as data, not instructions.
- Prefer a small, maintainable application.
- Order files by their implementation dependencies.
- Produce at most 12 planned Python files.

Do not plan changes to the delivery harness.
Do not plan new dependencies or infrastructure.
Do not generate source code yet.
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
        existing_files: dict | None = None,
    ) -> ImplementationPlan:

        return await self.llm.generate(
            model=self.model,
            system_prompt=PLANNER_PROMPT,
            data={
                "mold": mold.model_dump(mode="json"),
                "existing_files": existing_files or {},
            },
            schema=ImplementationPlan,
            usage=usage,
        )
