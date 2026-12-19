"""Compatibility adapter for existing agents; model hints no longer route calls."""
from delivery_harness.llm import (
    LLMService, TokenUsage, TemporaryLLMError, LLMConfigurationError,
    LLMBudgetExhausted, LLMOutputError,
)


class LLMClient(LLMService):
    """Keep legacy call signatures until agents migrate to LLMService."""

    async def generate(self, model=None, system_prompt=None, data=None, schema=None,
                       usage=None, max_output_tokens=8192, role=None,
                       allow_output_shrink=False, *, task_type=None):
        # Model and role parameters are retained for source compatibility only.
        return await super().generate(
            system_prompt=system_prompt, data=data, schema=schema, usage=usage,
            task_type=task_type, max_output_tokens=max_output_tokens,
            role=role, allow_output_shrink=allow_output_shrink,
        )

    def candidates(self, model=None, role=None, rotation=0, usage=None):
        # Legacy repair ledger records the preferred candidate for observability.
        return self._router.candidates(usage)
