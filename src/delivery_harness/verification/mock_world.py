from typing import Any

from delivery_harness.verification.suite_validation import schema_errors

from delivery_harness.models.verification import (
    VerificationCase,
)


def matches(
    actual: Any,
    expected: Any,
) -> bool:

    if isinstance(expected, dict):

        if not isinstance(actual, dict):
            return False

        return all(
            key in actual
            and matches(actual[key], value)
            for key, value in expected.items()
        )

    if isinstance(expected, list):

        if not isinstance(actual, list):
            return False

        return (
            len(actual) == len(expected)
            and all(
                matches(a, e)
                for a, e in zip(actual, expected)
            )
        )

    return actual == expected


class MockWorld:

    def __init__(
        self,
        case: VerificationCase,
        tool_schemas: list[dict],
    ):
        self.case = case

        self.tools = {
            tool["name"]: tool
            for tool in tool_schemas
        }

        self.calls = []
        self.errors = []

    async def call(
        self,
        name: str,
        arguments: dict,
    ) -> dict:

        self.calls.append({
            "tool": name,
            "arguments": arguments,
        })

        if name not in self.tools:

            self.errors.append(
                f"Unknown tool: {name}"
            )

            raise RuntimeError("Unknown tool")

        if name in self.case.forbidden_tools:

            self.errors.append(
                f"Forbidden tool called: {name}"
            )

            raise RuntimeError(
                "Forbidden tool"
            )

        schema = self.tools[name].get(
            "inputSchema",
            {},
        )

        required = schema.get(
            "required",
            [],
        )

        missing = [
            key
            for key in required
            if key not in arguments
        ]

        if missing:

            self.errors.append(
                f"Missing required arguments: {name}"
            )

            raise RuntimeError(
                "Missing required arguments"
            )

        properties = schema.get(
            "properties",
            {},
        )

        if "idempotency_key" in properties:

            if not arguments.get("idempotency_key"):

                self.errors.append(
                    f"Missing idempotency key: {name}"
                )

                raise RuntimeError(
                    "Missing idempotency key"
                )

        # Validate actual arguments, not just missing required fields.
        # Report schema paths/keywords, never private argument values.
        violations = schema_errors(schema, arguments)
        if violations:
            self.errors.extend(
                f"Invalid tool arguments: {name}: {violation}"
                for violation in violations
            )
            raise RuntimeError("Tool arguments violate public input schema")

        for fixture in self.case.fixtures:

            if (
                fixture.tool == name
                and matches(
                    arguments,
                    fixture.arguments,
                )
            ):
                return fixture.result

        self.errors.append(
            f"Unexpected tool invocation: {name}"
        )

        raise RuntimeError(
            "No matching mock fixture"
        )

    def verify(self) -> list[str]:

        errors = list(self.errors)

        for expectation in (
            self.case.expected_calls
        ):

            count = sum(
                1
                for call in self.calls
                if (
                    call["tool"]
                    == expectation.tool

                    and matches(
                        call["arguments"],
                        expectation.arguments,
                    )
                )
            )

            if count != expectation.count:

                errors.append(
                    f"{expectation.tool}: "
                    f"expected {expectation.count} "
                    f"calls, received {count}"
                )

        # Reject undeclared side effects even if
        # every expected operation was performed.
        for call in self.calls:

            schema = self.tools.get(
                call["tool"],
                {},
            ).get(
                "inputSchema",
                {},
            )

            properties = schema.get(
                "properties",
                {},
            )

            if "idempotency_key" not in properties:
                continue

            declared = any(
                expectation.tool == call["tool"]
                and matches(
                    call["arguments"],
                    expectation.arguments,
                )
                for expectation
                in self.case.expected_calls
            )

            if not declared:

                errors.append(
                    "Unexpected mutating call: "
                    f"{call['tool']}"
                )

        return errors


