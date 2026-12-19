import hashlib
import time

from contextlib import AbstractAsyncContextManager
from typing import Protocol

import httpx

from delivery_harness.models.mold import ProductMold

from delivery_harness.models.verification import (
    CaseResult,
    VerificationCase,
    VerificationReport,
    VerificationSuite,
)

from delivery_harness.infrastructure.repository import (
    ProductRepository,
)

from delivery_harness.verification.mock_world import (
    MockWorld,
)


def suite_digest(
    suite: VerificationSuite,
) -> str:

    return hashlib.sha256(
        suite.model_dump_json().encode()
    ).hexdigest()


class VerificationBackend(Protocol):

    def isolated_app(
        self,
        repository: ProductRepository,
        mold: ProductMold,
        world: MockWorld,
    ) -> AbstractAsyncContextManager[str]:
        """
        Start an isolated candidate application.

        Expose the mock world through MCP.
        Use a fresh product state directory.
        Inject only test credentials.
        Wait for application readiness.
        Yield the application's internal URL.
        Clean up after verification.
        """
        ...


class VerificationRunner:

    def __init__(
        self,
        backend: VerificationBackend,
    ):
        self.backend = backend

    async def run_case(
        self,
        repository: ProductRepository,
        mold: ProductMold,
        case: VerificationCase,
        trial: int,
    ) -> CaseResult:

        started = time.monotonic()

        errors = []

        world = MockWorld(
            case=case,
            tool_schemas=mold.tool_schemas,
        )

        try:

            async with self.backend.isolated_app(
                repository=repository,
                mold=mold,
                world=world,
            ) as base_url:

                async with httpx.AsyncClient(
                    base_url=base_url,
                    timeout=60,
                ) as client:

                    health = await client.get(
                        "/health"
                    )

                    health.raise_for_status()

                    if health.json().get("status") != (
                        "healthy"
                    ):
                        raise RuntimeError(
                            "Application unhealthy"
                        )

                    for step in case.deliveries:

                        response = await client.post(
                            "/deliver",
                            json={
                                "product_id": (
                                    mold.product_id
                                ),
                                "request_id": (
                                    step.request_id
                                ),
                                "kind": step.kind,
                                "virtual_now": (
                                    step.virtual_now
                                ),
                                "payload": (
                                    step.payload
                                ),
                            },
                        )

                        response.raise_for_status()

                        result = response.json()

                        if result.get("request_id") != (
                            step.request_id
                        ):
                            errors.append(
                                "Incorrect request ID"
                            )

                        if result.get("status") != (
                            step.expected_status
                        ):
                            errors.append(
                                "Unexpected delivery status"
                            )

        except httpx.HTTPStatusError as exc:

            # Record only public endpoint and status, never private
            # holdout inputs or response bodies.
            path = exc.request.url.path
            code = exc.response.status_code
            errors.append(f"HTTP {code} on {path}")

        except Exception as exc:

            errors.append(
                f"Execution error: "
                f"{type(exc).__name__}"
            )

        errors.extend(
            world.verify()
        )

        duration = int(
            (time.monotonic() - started)
            * 1000
        )

        return CaseResult(
            case_id=case.id,
            rule_ids=case.rule_ids,
            trial=trial,
            passed=not errors,
            errors=errors,
            duration_ms=duration,
        )

    async def run(
        self,
        repository: ProductRepository,
        mold: ProductMold,
        suite: VerificationSuite,
        commit_sha: str,
    ) -> VerificationReport:

        results = []

        for case in suite.cases:

            repetitions = (
                2 if case.money_moving else 1
            )

            for trial in range(
                1,
                repetitions + 1,
            ):

                result = await self.run_case(
                    repository=repository,
                    mold=mold,
                    case=case,
                    trial=trial,
                )

                results.append(result)

        covered = {
            rule_id
            for result in results
            if result.passed
            for rule_id in result.rule_ids
        }

        required = {
            rule.id
            for rule in mold.business_rules
        }

        return VerificationReport(
            product_id=mold.product_id,
            version=mold.version,
            commit_sha=commit_sha,
            suite_digest=suite_digest(suite),
            results=results,
            covered_rules=sorted(covered),
            missing_rules=sorted(
                required - covered
            ),
        )

