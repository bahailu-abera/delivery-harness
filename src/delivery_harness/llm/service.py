"""Public provider-independent LLM API."""
from .router import ModelRouter
from .schemas import TokenUsage


class LLMService:
    def __init__(self, settings):
        self._router = ModelRouter(settings)

    async def generate(self, *, system_prompt, data, schema, usage=None,
                       task_type=None, max_output_tokens=8192,
                       allow_output_shrink=False, role=None):
        """Generate validated structured output. No model name is needed."""
        usage = usage if usage is not None else TokenUsage()
        if task_type is not None:
            usage.task_type = task_type
        return await self._router.generate(
            system_prompt=system_prompt, data=data, schema=schema,
            usage=usage, max_output_tokens=max_output_tokens,
            allow_output_shrink=allow_output_shrink, role=role,
        )

    def accept_task(self, usage):
        """Confirm downstream acceptance, not merely a schema-valid response."""
        if usage.last_model:
            self._router._remember_success(usage, usage.last_model)

    @property
    def budget(self):
        return self._router.budget

    async def close(self):
        await self._router.close()
