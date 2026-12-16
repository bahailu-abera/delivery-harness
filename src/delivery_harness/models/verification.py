from typing import Any, Literal

from pydantic import BaseModel, Field


class MockResponse(BaseModel):
    tool: str
    arguments: dict[str, Any]
    result: dict[str, Any]


class ToolExpectation(BaseModel):
    tool: str
    arguments: dict[str, Any]
    count: int = Field(default=1, ge=0)


class DeliveryStep(BaseModel):
    kind: str
    virtual_now: str
    payload: dict[str, Any]

    # Reuse this value to test duplicate deliveries.
    request_id: str

    expected_status: Literal[
        "handled",
        "deferred",
        "rejected",
    ]


class VerificationCase(BaseModel):
    id: str
    description: str
    rule_ids: list[str]

    money_moving: bool

    fixtures: list[MockResponse]
    deliveries: list[DeliveryStep]

    expected_calls: list[ToolExpectation]
    forbidden_tools: list[str]


class VerificationSuite(BaseModel):
    cases: list[VerificationCase]


class CaseResult(BaseModel):
    case_id: str
    rule_ids: list[str]
    trial: int
    passed: bool
    errors: list[str]
    duration_ms: int


class VerificationReport(BaseModel):
    product_id: str
    version: str
    commit_sha: str
    suite_digest: str

    results: list[CaseResult]
    covered_rules: list[str]
    missing_rules: list[str]

    @property
    def passed(self) -> bool:
        return (
            bool(self.results)
            and not self.missing_rules
            and all(
                result.passed
                for result in self.results
            )
        )
