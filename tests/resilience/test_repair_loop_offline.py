"""Exercise the actual loop with stubs, without contacting a provider or Sim Hours."""
import ast
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

src = Path(__file__).resolve().parents[2] / "src/delivery_harness/orchestration/pipeline.py"
tree = ast.parse(src.read_text())
pipeline = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Pipeline")
method = next(n for n in pipeline.body if isinstance(n, ast.AsyncFunctionDef)
              and n.name == "verify_with_repairs")


class ReleaseRejected(Exception):
    pass


class TemporaryOutage(Exception):
    pass


def atomic_json(path, data):
    path.write_text(json.dumps(data))


def parse(data):
    return NS(**json.loads(data))


globals_for_method = {
    "logger": NS(info=lambda *a: None, warning=lambda *a: None),
    "ImplementationPlan": NS(model_validate_json=lambda s: NS(tasks=[NS(id="T1"), NS(id="T2")])),
    "VerificationReport": NS(model_validate_json=parse),
    "suite_digest": lambda s: "suite-digest",
    "ReleaseRejected": ReleaseRejected, "atomic_json": atomic_json, "json": json,
}
exec(compile(ast.Module(body=[method], type_ignores=[]), str(src), "exec"), globals_for_method)
verify = globals_for_method["verify_with_repairs"]


class RepairTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        (self.directory / "plan.json").write_text("{}")
        self.order = NS(order_id="order", product_id="product", storage_order_id="scoped")
        self.mold = NS(version="1")
        self.repo = NS(path=self.directory)
        self.repair_rounds = []
        self.verify_rounds = []
        self.harness = NS(
            settings=NS(max_verification_attempts=4),
            orders=NS(db=NS(execute=AsyncMock())),
            repair_feedback_for=lambda report, plan: {
                "failed_rule_ids": ["R1"], "public_interface_errors": [],
                "observed_tool_errors": [], "delivery_status_mismatch": True,
                "repair_task_ids": ["T1"], "instruction": "Fix public rule",
            }
        )

        async def verify_product(**kwargs):
            attempt = kwargs["attempt"]
            self.verify_rounds.append(attempt)
            report = NS(commit_sha=kwargs["commit_sha"], suite_digest="suite-digest",
                        passed=(attempt == 3))
            atomic_json(self.directory / f"report-{attempt}.json", vars(report))
            if not report.passed:
                raise ReleaseRejected("Verification failed")
            return report
        self.harness.verify_product = verify_product

        async def repair(*args):
            manifest = args[-1]
            attempt = manifest["attempt"]
            self.repair_rounds.append(attempt)
            sha = "sha" + str(attempt)
            atomic_json(self.directory / "verification-progress.json",
                        {"suite_digest": "suite-digest", "candidate_sha": sha,
                         "next_attempt": attempt + 1})
            (self.directory / "repair-pending.json").unlink()
            return sha
        self.harness.resume_candidate_repair = repair

    async def run_loop(self, commit="initial"):
        return await verify(self.harness, self.order, self.mold, self.repo, commit,
                            NS(), self.directory)

    async def test_repair_until_pass(self):
        sha, report = await self.run_loop()
        self.assertTrue(report.passed)
        self.assertEqual(sha, "sha2")
        self.assertEqual(self.verify_rounds, [1, 2, 3])
        self.assertEqual(self.repair_rounds, [1, 2])
        self.harness.orders.db.execute.assert_not_awaited()

    async def test_resume_after_outage(self):
        original = self.harness.resume_candidate_repair
        self.harness.resume_candidate_repair = AsyncMock(side_effect=TemporaryOutage())
        with self.assertRaises(TemporaryOutage):
            await self.run_loop()
        self.assertTrue((self.directory / "repair-pending.json").exists())
        self.harness.resume_candidate_repair = original
        _, report = await self.run_loop()
        self.assertTrue(report.passed)
        self.assertEqual(self.verify_rounds, [1, 2, 3])

    async def test_budget_exhaustion_does_not_approve(self):
        self.harness.settings.max_verification_attempts = 2
        with self.assertRaises(ReleaseRejected):
            await self.run_loop()
        self.assertEqual(self.verify_rounds, [1, 2])
        self.assertEqual(self.repair_rounds, [1])
        self.harness.orders.db.execute.assert_awaited_once()
        self.assertIn("status = 'rejected'", self.harness.orders.db.execute.call_args.args[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
