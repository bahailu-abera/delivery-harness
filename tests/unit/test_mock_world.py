import pytest

from delivery_harness.models.verification import (
    VerificationCase,
    MockResponse,
    ToolExpectation,
)

from delivery_harness.verification.mock_world import (
    MockWorld,
)


@pytest.mark.asyncio
async def test_expected_side_effect():

    case = VerificationCase(
        id="case-1",
        description="Single refund",
        rule_ids=["R1"],
        money_moving=True,
        fixtures=[
            MockResponse(
                tool="refund",
                arguments={
                    "amount": 1000,
                },
                result={
                    "success": True,
                },
            )
        ],
        deliveries=[],
        expected_calls=[
            ToolExpectation(
                tool="refund",
                arguments={
                    "amount": 1000,
                },
                count=1,
            )
        ],
        forbidden_tools=[],
    )

    world = MockWorld(
        case=case,
        tool_schemas=[
            {
                "name": "refund",
                "inputSchema": {
                    "required": [
                        "amount",
                        "idempotency_key",
                    ],
                    "properties": {
                        "amount": {},
                        "idempotency_key": {},
                    },
                },
            }
        ],
    )

    await world.call(
        "refund",
        {
            "amount": 1000,
            "idempotency_key": "refund-1",
        },
    )

    assert world.verify() == []

    # Deliberately simulate a duplicate refund.
    await world.call(
        "refund",
        {
            "amount": 1000,
            "idempotency_key": "refund-1",
        },
    )

    assert world.verify() != []
