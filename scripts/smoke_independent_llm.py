"""Explicit opt-in paid smoke test. No Sim Hours or GitHub calls."""
import asyncio
from pydantic import BaseModel
from delivery_harness.config import get_settings
from delivery_harness.llm import LLMService, TokenUsage


class Result(BaseModel):
    success: bool
    message: str


async def main():
    service = LLMService(get_settings())
    try:
        if service.budget is None:
            raise SystemExit("Paid routing disabled or paid key not available")
        for task, expected in (
            ("planning", "openrouter/deepseek/deepseek-v3.2"),
            ("debugging", "openrouter/anthropic/claude-sonnet-5"),
        ):
            usage = TokenUsage(task_type=task, complexity="hard", stage=task)
            result = await service.generate(
                system_prompt="Return success=true and message='OK'.",
                data={}, schema=Result, usage=usage, max_output_tokens=512,
            )
            print(task, result.model_dump(), usage.models)
            if not result.success or not usage.models or usage.models[-1] != expected:
                raise SystemExit("Requested paid model did not succeed; inspect harness logs")
        print("Paid weekly budget:", service.budget.summary())
    finally:
        await service.close()


if __name__ == "__main__":
    asyncio.run(main())
