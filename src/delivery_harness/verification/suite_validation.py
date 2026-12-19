"""Validate independent examiner artifacts against public contracts.

Patterns are partial; actual world tool invocations are full JSON Schema inputs.
Validation is independent of application code, execution outcomes and scores.
"""
from copy import deepcopy

from jsonschema.validators import validator_for


def _partial_schema(schema):
    """Keep property constraints but relax presence constraints for partial patterns."""
    if not isinstance(schema, dict):
        return schema
    schema = deepcopy(schema)
    for key in ("required", "minProperties", "dependentRequired", "dependentSchemas"):
        schema.pop(key, None)
    for key in ("properties", "patternProperties", "$defs", "definitions"):
        if isinstance(schema.get(key), dict):
            schema[key] = {name: _partial_schema(value)
                           for name, value in schema[key].items()}
    for key in ("items", "additionalProperties", "propertyNames", "contains",
                "if", "then", "else", "not"):
        if isinstance(schema.get(key), dict):
            schema[key] = _partial_schema(schema[key])
    for key in ("allOf", "anyOf", "oneOf", "prefixItems"):
        if isinstance(schema.get(key), list):
            schema[key] = [_partial_schema(value) for value in schema[key]]
    return schema


def schema_errors(schema, arguments, *, partial=False):
    schema = _partial_schema(schema) if partial else schema
    cls = validator_for(schema)
    cls.check_schema(schema)
    errors = []
    for error in cls(schema).iter_errors(arguments):
        # Never include instance values or dynamic property paths in feedback.
        # Only expose the public top-level schema property when known.
        path = list(error.absolute_path)
        field = path[0] if path and path[0] in schema.get("properties", {}) else "<root>"
        errors.append(f"{field}: {error.validator}")
    return sorted(set(errors))


def compatible(left, right):
    """Whether two partial patterns have a possible common matching input."""
    if isinstance(left, dict) and isinstance(right, dict):
        return all(compatible(left[k], right[k]) for k in left.keys() & right.keys())
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(compatible(a,b) for a,b in zip(left,right))
    if isinstance(left, (dict,list)) or isinstance(right, (dict,list)):
        return False
    return left == right


# Free-form descriptive fields should not distinguish mock mutation
# responses unless a positive behavioral assertion requires that value.
# Structured enum/const values are public contract constraints, not prose.
FREE_TEXT_FIELDS = {
    "reason", "note", "message", "text", "comment", "body", "reply",
}


def fixture_only_prose_fields(fixture, positive, schema):
    properties = schema.get("properties", {})
    related = [
        expectation for expectation in positive
        if expectation.tool == fixture.tool
        and compatible(expectation.arguments, fixture.arguments)
    ]
    if not related:
        return []
    defects = []
    for field in fixture.arguments.keys() & FREE_TEXT_FIELDS:
        spec = properties.get(field, {})
        if not isinstance(spec, dict) or spec.get("type") != "string":
            continue
        if "enum" in spec or "const" in spec:
            continue
        # A response fixture must not impose a new prose constraint
        # on every matching invocation without a corresponding assertion.
        if any(field not in expectation.arguments for expectation in related):
            defects.append(field)
    return sorted(defects)


def validate_suite(mold, suite):
    errors = []
    required = {rule.id for rule in mold.business_rules}
    tools = {tool["name"]: tool for tool in mold.tool_schemas}
    covered = set()
    ids = set()
    if not suite.cases:
        errors.append("Suite has no cases")
    for case in suite.cases:
        prefix = f"Case {case.id}: "
        def fail(message):
            errors.append(prefix + message)
        if case.id in ids:
            fail("duplicate case ID")
        ids.add(case.id)
        if not case.rule_ids or not set(case.rule_ids) <= required:
            fail("missing or unknown business rule IDs")
        covered.update(case.rule_ids)
        if not case.deliveries:
            fail("no deliveries")
        if not case.expected_calls and not case.forbidden_tools:
            fail("no side-effect assertions")
        forbidden = set(case.forbidden_tools)
        positive = [expectation for expectation in case.expected_calls if expectation.count > 0]
        for name in forbidden:
            if name not in tools:
                fail(f"unknown forbidden tool {name}")
        for item in [*case.fixtures, *case.expected_calls]:
            if item.tool not in tools:
                fail(f"unknown tool {item.tool}")
                continue
            schema = tools[item.tool].get("inputSchema", {})
            for defect in schema_errors(schema, item.arguments, partial=True):
                fail(f"{item.tool} invalid argument pattern: {defect}")
        for expectation in positive:
            if expectation.tool in forbidden:
                fail(f"{expectation.tool} is both expected and forbidden")
            if not any(f.tool == expectation.tool
                       and compatible(f.arguments, expectation.arguments)
                       for f in case.fixtures):
                fail(f"missing compatible response fixture for expected tool {expectation.tool}")
        for fixture in case.fixtures:
            if fixture.tool in forbidden:
                fail(f"response fixture for forbidden tool {fixture.tool}")
            tool = tools.get(fixture.tool, {})
            schema = tool.get("inputSchema", {})
            if tool.get("outputSchema"):
                for defect in schema_errors(tool["outputSchema"], fixture.result):
                    fail(f"{fixture.tool} invalid result schema: {defect}")
            if "idempotency_key" in schema.get("properties", {}):
                if not any(e.tool == fixture.tool and compatible(e.arguments, fixture.arguments)
                           for e in positive):
                    fail(f"mutating fixture without positive expectation: {fixture.tool}")
                for field in fixture_only_prose_fields(fixture, positive, schema):
                    fail(f"{fixture.tool} fixture constrains free-form {field!r} "
                         "without a corresponding behavioral assertion; use stable "
                         "business arguments for the response pattern")

    if required - covered:
        errors.append(f"Uncovered business rules: {sorted(required - covered)}")
    return errors
