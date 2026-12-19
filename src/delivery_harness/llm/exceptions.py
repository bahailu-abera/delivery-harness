"""Standardized LLM errors shared with the pipeline."""

class TemporaryLLMError(RuntimeError):
    """No eligible model currently available; retry from durable checkpoints."""


class LLMConfigurationError(RuntimeError):
    """All candidates failed permanently or returned unusable responses."""


class LLMBudgetExhausted(RuntimeError):
    """No eligible model succeeded and paid spending is blocked by budget."""


class LLMOutputError(ValueError):
    """All responding models failed structured output validation."""


