"""Provider-independent request usage and accounting metadata."""
from dataclasses import dataclass, field

@dataclass
class TokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0
    complete: bool = True
    role: str | None = None
    rotation: int = 0
    stage: str | None = None
    run_id: str | None = None
    order_id: str | None = None
    task_id: str | None = None
    complexity: str = "normal"
    task_attempt: int = 0
    repair_round: int = 0
    task_type: str | None = None
    last_model: str | None = None
    rejected_models: dict[str, int] = field(default_factory=dict)
    last_rejected_model: str | None = None
    models: list[str] = field(default_factory=list)

    def add(self, metadata):
        self.calls += 1
        prompt = getattr(metadata, "prompt_tokens", None)
        completion = getattr(metadata, "completion_tokens", None)
        if prompt is None or completion is None:
            self.complete = False
        self.input_tokens += prompt or 0
        # LiteLLM's completion_tokens already includes reasoning when reported.
        self.output_tokens += completion or 0


