"""No real network calls; SQLite transactions and routing are real."""
import os
import sys
import json
import tempfile
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from concurrent.futures import ThreadPoolExecutor

from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
fake = types.ModuleType("litellm")
fake.Router = lambda **kw: NS(acompletion=AsyncMock(), config=kw)
fake.get_supported_openai_params = lambda **kw: ["response_format"]
fake.token_counter = lambda **kw: 400
with patch.dict(sys.modules, {"litellm": fake}):
    from delivery_harness.llm import LLMService, TokenUsage, TemporaryLLMError
    from delivery_harness.agents.llm import LLMClient
    from delivery_harness.llm.budget import BudgetLedger
    from delivery_harness.llm.policy import task_complexity

ECONOMY = "openrouter/deepseek/test"
PREMIUM = "openrouter/anthropic/test"
FREE = "gemini/flash"
SECOND = "gemini/lite"

class Result(BaseModel):
    success: bool

class Error(Exception):
    def __init__(self, code):
        self.status_code = code

def response(content='{"success":true}'):
    return NS(choices=[NS(message=NS(content=content))],
              usage=NS(prompt_tokens=100, completion_tokens=50))

class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "usage.db"
        env = patch.dict(os.environ, {"LLM_FREE_MODELS": f"{FREE},{SECOND}",
                "LLM_PAID_TUTOR_KEY":"fake-key"})
        env.start()
        self.addCleanup(env.stop)
        self.settings = NS(llm_paid_enabled=True, llm_paid_budget_usd="2.7",
            llm_paid_stage_limits_json="{}", llm_model_token_limits_json="{}",
            llm_paid_models_json=json.dumps([
                {"model": m, "tier": t, "api_key_env":"LLM_PAID_TUTOR_KEY",
                "input_usd_per_million": p, "output_usd_per_million": p,
                "api_base":"https://openrouter.ai/api/v1"}
                for m,t,p in [(ECONOMY,"economy",1),(PREMIUM,"premium",2)]
            ]), database_path=self.path, gemini_api_key=None,
            llm_request_timeout=10, llm_attempts_per_model=1, llm_cooldown_seconds=60)

    async def call(self, service, **kwargs):
        return await service.generate(system_prompt="test", data={}, schema=Result,
                                     max_output_tokens=100, **kwargs)

    def test_policy_and_legacy_stage(self):
        service = LLMClient(self.settings)
        self.assertEqual(service.candidates("groq/ignored", usage=TokenUsage(stage="building", complexity="hard"))[0], PREMIUM)
        self.assertEqual(service.candidates(usage=TokenUsage(stage="building",complexity="simple"))[0], FREE)
        self.assertEqual(service.candidates(usage=TokenUsage(stage="planning"))[0], ECONOMY)
        self.assertEqual(service.candidates(usage=TokenUsage(stage="examining"))[0], PREMIUM)
        self.assertEqual(service.candidates(usage=TokenUsage()), [FREE, SECOND])

    async def test_public_interface_and_accounting(self):
        service = LLMService(self.settings)
        service._router.router.acompletion.return_value = response()
        usage = TokenUsage(complexity="hard")
        self.assertTrue((await self.call(service, task_type="code", usage=usage)).success)
        self.assertEqual(usage.models, [PREMIUM])
        self.assertEqual(service.budget.summary()["used_micro_usd"], 300)
        self.assertEqual(LLMService(self.settings).budget.summary()["used_micro_usd"], 300)

    async def test_fallback_and_cooldown(self):
        service = LLMService(self.settings)
        rpc = service._router.router.acompletion
        rpc.side_effect = [Error(503), response(), response()]
        await self.call(service, task_type="debugging")
        await self.call(service, task_type="debugging")
        aliases = service._router.aliases
        self.assertEqual([c.kwargs["model"] for c in rpc.call_args_list],
                         [aliases[PREMIUM], aliases[ECONOMY], aliases[ECONOMY]])
        self.assertGreater(service.budget.summary()["used_micro_usd"], 300)

    async def test_invalid_schema_feedback_fallback(self):
        service = LLMService(self.settings)
        rpc = service._router.router.acompletion
        rpc.side_effect = [response("{}"), response()]
        await self.call(service, task_type="test_generation")
        self.assertEqual(rpc.call_count, 2)
        self.assertIn("Previous output was invalid", rpc.call_args.kwargs["messages"][-1]["content"])

    async def test_budget_exhaustion_falls_back_free(self):
        self.settings.llm_paid_budget_usd = "0"
        service = LLMService(self.settings)
        service._router.router.acompletion.return_value = response()
        usage = TokenUsage(stage="mold")
        await self.call(service, usage=usage)
        self.assertEqual(usage.models, [FREE])

    async def test_disabled_paid_not_registered(self):
        self.settings.llm_paid_enabled = False
        service = LLMService(self.settings)
        self.assertEqual(set(service._router.aliases), {FREE, SECOND})
        self.assertIsNone(service.budget)

    async def test_legacy_signature(self):
        client = LLMClient(self.settings)
        client._router.router.acompletion.return_value = response()
        usage = TokenUsage(stage="building", complexity="simple")
        await client.generate("groq/ignored", "test", {}, Result, usage)
        self.assertEqual(usage.models, [FREE])

    def test_week_boundary_and_reservations(self):
        ledger = BudgetLedger(self.path, "1", "{}")
        self.assertEqual(ledger.week_start(datetime(2026,12,20,23,59,tzinfo=timezone.utc)), "2026-12-14 00:00:00")
        self.assertEqual(ledger.week_start(datetime(2026,12,21,0,0,tzinfo=timezone.utc)), "2026-12-21 00:00:00")
        def reserve():
            return ledger.reserve(run_id="r",order_id="o",stage="repair",task_id=None,
                model=PREMIUM,input_estimate=1,output_limit=1,amount=200000)
        with ThreadPoolExecutor(max_workers=8) as pool:
            ids = [i for i in pool.map(lambda _: reserve(), range(10)) if i]
        self.assertEqual(len(ids), 5)
        ledger.settle(ids[0], 200000, 1, 1)
        db = ledger.connect()
        try:
            db.execute("UPDATE llm_paid_usage SET created_at='2000-01-01 00:00:00', updated_at='2000-01-01 00:00:00'")
        finally:
            db.close()
        self.assertEqual(ledger.summary()["used_micro_usd"], 800000)
        self.assertIsNotNone(reserve())
        self.assertIsNone(reserve())

if __name__ == "__main__":
    unittest.main(verbosity=2)
