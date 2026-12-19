"""One-time adoption of explicitly confirmed, completed repair tasks.

Only for an existing failed, unverified candidate from before repair journaling.
No LLM calls, network calls, release approval, Git commits or SQL mutations.
"""
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

from delivery_harness.config import get_settings
from delivery_harness.infrastructure.build_checkpoint import BuildCheckpoint, atomic_json
from delivery_harness.infrastructure.sandbox import Workspace
from delivery_harness.models.mold import ProductMold
from delivery_harness.models.product import ImplementationPlan
from delivery_harness.models.verification import VerificationReport, VerificationSuite
from delivery_harness.orchestration.pipeline import Pipeline
from delivery_harness.verification.runner import suite_digest
from delivery_harness.verification.suite_validation import validate_suite


def main():
    if len(sys.argv) < 3:
        raise SystemExit("Usage: recover_legacy_repair.py RUN_ID COMPLETED_TASK [COMPLETED_TASK ...]")
    run_id, *completed = sys.argv[1:]
    root = Path(get_settings().data_dir)
    db = sqlite3.connect(f"file:{root / 'state/harness.db'}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        orders = db.execute(
            "SELECT * FROM orders WHERE run_id=? AND state='failed' AND runnable=1 AND stage='repair'",
            (run_id,),
        ).fetchall()
        if len(orders) != 1:
            raise RuntimeError("Expected exactly one failed runnable repair order; inspect order state")
        order = orders[0]
        product, order_key = order["product_id"], order["order_id"]
        releases = db.execute(
            "SELECT * FROM releases WHERE product_id=? AND order_id=? AND status='candidate'",
            (product, order_key),
        ).fetchall()
        if len(releases) != 1:
            raise RuntimeError("Expected one unverified candidate release")
        release = releases[0]
    finally:
        db.close()
    base = release["commit_sha"]
    product_dir = Pipeline.safe_id(product)
    order_dir = Pipeline.safe_id(order_key)
    directory = root / "holdouts" / product_dir / order_dir
    journal = directory / "repair-checkpoint.json"
    pending = directory / "repair-pending.json"
    if journal.exists() or pending.exists():
        raise RuntimeError("Repair journal already exists; do not overwrite it")
    mold = ProductMold.model_validate_json(
        (root / "products" / product_dir / "orders" / order_dir / "mold.json").read_text()
    )
    suite = VerificationSuite.model_validate_json((directory / "suite.json").read_text())
    if mold.product_id != product or mold.version != release["version"] or validate_suite(mold, suite):
        raise RuntimeError("Mold identity or holdout suite invalid")
    reports = []
    for path in directory.glob("report-*.json"):
        report = VerificationReport.model_validate_json(path.read_text())
        if report.commit_sha == base and report.suite_digest == suite_digest(suite):
            reports.append((int(path.stem.split("-")[-1]), report))
    if not reports:
        raise RuntimeError("No report for the current candidate and suite")
    attempt, report = max(reports, key=lambda pair: pair[0])
    if report.passed or attempt >= get_settings().max_build_attempts:
        raise RuntimeError("Report does not qualify for a repair")
    def git(path, *args):
        return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()
    matches = []
    for marker in (root / "repositories" / product_dir).rglob(".git"):
        repo = marker.parent
        if git(repo, "rev-parse", "HEAD") == base:
            matches.append(repo)
    if len(matches) != 1:
        raise RuntimeError("Could not uniquely identify candidate repository")
    repo = matches[0]
    plan = ImplementationPlan.model_validate_json((repo / "plan.json").read_text())
    feedback = Pipeline.repair_feedback_for(report, plan)
    selected = feedback["repair_task_ids"]
    tasks = [task for task in plan.tasks if task.id in selected]
    if not completed or completed != [task.id for task in tasks[:len(completed)]]:
        raise RuntimeError("Confirmed tasks must be the ordered prefix of this repair plan")
    allowed = {path for task in tasks if task.id in completed for path in task.files}
    dirty = set(git(repo, "diff", "--name-only", "HEAD").splitlines())
    dirty.update(git(repo, "ls-files", "--others", "--exclude-standard").splitlines())
    if not dirty.issubset(allowed):
        raise RuntimeError("Unexpected changed files: " + repr(sorted(dirty - allowed)))
    workspace = Workspace(repo)
    snapshot = workspace.snapshot()
    for path in allowed:
        if path.endswith(".py") and path in snapshot:
            compile(snapshot[path], path, "exec")
    journal_plan = plan.model_copy(update={"tasks": tasks})
    checkpoint = BuildCheckpoint(journal, mold, journal_plan, workspace)
    checkpoint.state["completed"] = completed
    checkpoint.save()
    atomic_json(pending, {
        "base_sha": base, "suite_digest": suite_digest(suite),
        "attempt": attempt, "feedback": feedback,
    })
    print("Adopted unverified repair tasks:", completed)
    print("Remaining repair tasks:", [task.id for task in tasks[len(completed):]])
    print("Candidate remains unverified. Requeue only if the run is still active.")


if __name__ == "__main__":
    main()
