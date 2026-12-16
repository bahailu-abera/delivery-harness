from typing import Any, Literal

from pydantic import BaseModel, Field


class InterviewAnswer(BaseModel):
    id: str
    persona_id: str
    question: str
    answer: Any


class DiscoveryResult(BaseModel):
    order_id: str
    product_id: str
    request_text: str
    virtual_now: str

    world_view: dict[str, Any]
    tools: list[dict[str, Any]]
    interviews: list[InterviewAnswer]

    unanswered_questions: list[str] = Field(
        default_factory=list
    )


class DiscoveryQuestion(BaseModel):
    persona_id: str
    question: str = Field(
        min_length=1,
        max_length=500,
    )


class DiscoveryDecision(BaseModel):
    questions: list[DiscoveryQuestion]

    sufficient: bool
    reason: str

    unanswered_questions: list[str] = Field(
        default_factory=list
    )


class BusinessRule(BaseModel):
    id: str
    description: str
    conditions: list[str]
    actions: list[str]
    exceptions: list[str]

    source: Literal[
        "client",
        "default",
        "inherited",
    ]

    evidence: list[str]
    rationale: str


class DesignDecision(BaseModel):
    topic: str
    decision: str

    source: Literal[
        "client",
        "default",
        "inherited",
    ]

    rationale: str
    evidence: list[str]


class ServiceRequirement(BaseModel):
    tool_name: str
    purpose: str
    mutating: bool
    safeguards: list[str]


class EventRequirement(BaseModel):
    kind: str
    description: str
    required_fields: list[str]
    expected_behavior: list[str]


class SuccessCriterion(BaseModel):
    id: str
    description: str
    measurement: str
    target: str

    source: Literal[
        "client",
        "default",
        "inherited",
    ]

    evidence: list[str]
    rationale: str


class MoldContent(BaseModel):
    product_name: str
    objective: str

    business_rules: list[BusinessRule]
    decisions: list[DesignDecision]
    services: list[ServiceRequirement]
    events: list[EventRequirement]
    success_criteria: list[SuccessCriterion]

    state_requirements: list[str]
    failure_handling: list[str]
    safety_constraints: list[str]
    unresolved_questions: list[str]


class ProductMold(MoldContent):
    schema_version: str = "1.0"

    product_id: str
    order_id: str
    run_id: str
    version: str
    client_name: str
    order_kind: Literal["new_product", "change"]

    tool_schemas: list[dict[str, Any]]
