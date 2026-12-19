"""Task-aware policies; no provider calls or workflow orchestration."""

def task_complexity(task):
    """Conservative heuristic based on requirements, dependencies and task semantics."""
    words = task.description.casefold()
    rules = len(task.rule_ids)
    if rules >= 3 or len(task.dependencies) >= 3 or any(
        word in words for word in ("idempoten", "transaction", "approval", "concurren",
                                   "payment", "refund", "business rule", "webhook",
                                   "state machine", "reconciliation")
    ):
        return "hard"
    if rules == 0 and len(task.files) <= 1 and any(
        word in words for word in ("dependenc", "configuration", "readme", "documentation", "package")
    ):
        return "simple"
    return "normal"



# Existing stage metadata translates to a generic task category at the boundary.
STAGE_TASKS = {
    "discovery": "reasoning", "mold": "specification",
    "planning": "planning", "building": "code",
    "examining": "test_generation", "repair": "debugging",
}


def route_candidates(free, paid, *, task_type=None, complexity="normal",
                     attempt=0, repair_round=0):
    economy = [model for model, spec in paid.items() if spec.tier == "economy"]
    premium = [model for model, spec in paid.items() if spec.tier == "premium"]
    # Unknown/unclassified work is intentionally never allowed to spend money.
    if task_type not in set(STAGE_TASKS.values()) | {"generation"}:
        return list(free)
    # Optional premium-first routing for all classified stages.
    import os
    if os.getenv("LLM_ROUTING_MODE") == "premium_first":
        return premium + economy + free

    if task_type in {"specification", "test_generation", "debugging"}:
        return premium + economy + free
    if task_type == "code":
        if complexity == "hard" or attempt > 0:
            return premium + economy + free
        if complexity == "simple":
            return free + economy + premium
        return economy + premium + free
    if task_type == "planning":
        return (premium + economy + free if attempt > 0
                else economy + premium + free)
    if complexity == "hard" or attempt > 0:
        return economy + premium + free
    if task_type == "reasoning" and complexity == "normal" and len(free) > 1:
        return free[1:2] + economy + free[:1] + free[2:] + premium
    return free + economy + premium
