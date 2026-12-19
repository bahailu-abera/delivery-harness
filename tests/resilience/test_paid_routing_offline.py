"""Verify actual routing/budget code without external requests."""
import asyncio
import json
import os
import sys
import tempfile
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
fake = types.ModuleType("litellm")
fake.Router = lambda **kw: NS(acompletion=AsyncMock(), config=kw)
fake.get_supported_openai_params = lambda **kw: ["response_format"]
fake.token_counter = lambda **kw: 400
with patch.dict(sys.modules, {"litellm": fake}):
    from delivery_harness.agents.llm import (
        LLMClient, TokenUsage, LLMBudgetExhausted, LLMConfigurationError, TemporaryLLMError,
    )
    from delivery_harness.agents.routing_policy import task_complexity
    from delivery_harness.infrastructure.llm_budget import BudgetLedger, token_charge

class Result(BaseModel):
    success: bool

class ProviderError(Exception):
    def __init__(self, status, message=""):
        super().__init__(message)
        self.status_code = status

def response(content='{"success":true}', usage=True):
    return NS(choices=[NS(message=NS(content=content))],
              usage=NS(prompt_tokens=100, completion_tokens=50) if usage else None)

MODELS = [
    {"model":"provider/economy","tier":"economy","api_key_env":"LLM_PAID_TUTOR_KEY",
     "input_usd_per_million":1,"output_usd_per_million":2},
    {"model":"provider/premium","tier":"premium","api_key_env":"LLM_PAID_TUTOR_KEY",
     "input_usd_per_million":2,"output_usd_per_million":4},
]

class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/"test.db"

    def reserve(self, ledger, amount=300000, stage="building"):
        return ledger.reserve(run_id="run",order_id="order",stage=stage,task_id="T1",
                              model="provider/model",input_estimate=100,output_limit=100,
                              amount=amount)

    def test_charge_and_rounding(self):
        self.assertEqual(token_charge(20000,4000,"0.3","1.2"),10800)
        self.assertEqual(token_charge(1,0,"0.01","1"),1)

    def test_persistent_budget_and_settlement(self):
        a=BudgetLedger(self.path, "1", "{}")
        call=self.reserve(a,700000)
        self.assertTrue(call)
        self.assertIsNone(self.reserve(a,400000))
        a.settle(call,200000,10,20)
        b=BudgetLedger(self.path,"1","{}")
        self.assertEqual(b.summary()["used_micro_usd"],200000)
        self.assertTrue(self.reserve(b,800000))
        self.assertIsNone(self.reserve(b,1))

    def test_uncertain_and_restart_keep_reservations(self):
        a=BudgetLedger(self.path,"1","{}")
        call=self.reserve(a,500000)
        a.uncertain(call,"timeout")
        self.assertTrue(self.reserve(a,500000))
        b=BudgetLedger(self.path,"1","{}")
        self.assertIsNone(self.reserve(b,1))
        self.assertEqual(b.summary()["used_micro_usd"],1000000)

    def test_stage_budget(self):
        a=BudgetLedger(self.path,"3",'{"building":0.2}')
        self.assertIsNone(self.reserve(a,200001))
        self.assertTrue(self.reserve(a,200000))
        self.assertTrue(self.reserve(a,300000,"repair"))

    def test_concurrent_reservations(self):
        a=BudgetLedger(self.path,"1","{}")
        with ThreadPoolExecutor(max_workers=8) as pool:
            successes=list(pool.map(lambda _: self.reserve(a,200000), range(12)))
        self.assertEqual(sum(x is not None for x in successes),5)

    def test_actual_overage_blocks_later_requests(self):
        a=BudgetLedger(self.path,"1","{}")
        call=self.reserve(a,100000)
        a.settle(call,1100000,100,200)
        self.assertIsNone(self.reserve(a,1))
        self.assertEqual(a.summary()["used_micro_usd"],1100000)

class RoutingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings=NS(
            gemini_api_key=None,builder_model="gemini-test",examiner_model="gemini-test",
            builder_fallback_models="groq/test",examiner_fallback_models="groq/test",
            repair_models="",llm_request_timeout=10,llm_attempts_per_model=2,
            llm_cooldown_seconds=60,llm_paid_enabled=True,llm_paid_models_json=json.dumps(MODELS),
            llm_paid_budget_usd="3",llm_paid_stage_limits_json="{}",
            llm_model_token_limits_json="{}",database_path=Path(self.tmp.name)/"test.db",
        )
        self.env=patch.dict(os.environ,{"LLM_PAID_TUTOR_KEY":"test-key"})
        self.env.start()
        self.addCleanup(self.env.stop)

    async def call(self, client, usage, max_tokens=100):
        return await client.generate("gemini-test","test",{},Result,usage,max_output_tokens=max_tokens)

    async def test_simple_free_no_charges(self):
        client=LLMClient(self.settings)
        client.router.acompletion.return_value=response()
        self.assertTrue((await self.call(client,TokenUsage(stage="building",complexity="simple"))).success)
        self.assertEqual(client.router.acompletion.call_args.kwargs["model"],client.aliases["gemini/gemini-test"])
        self.assertEqual(client.budget.summary()["used_micro_usd"],0)

    async def test_hard_economy_preference(self):
        client=LLMClient(self.settings)
        client.router.acompletion.return_value=response()
        await self.call(client,TokenUsage(stage="building",complexity="hard"))
        self.assertEqual(client.router.acompletion.call_args.kwargs["model"],client.aliases["provider/economy"])
        self.assertEqual(client.budget.summary()["used_micro_usd"],200)

    async def test_later_repair_premium_and_bill_invalid_output(self):
        client=LLMClient(self.settings)
        client.router.acompletion.side_effect=[response("{}"),response()]
        await self.call(client,TokenUsage(stage="repair",role="repair",complexity="hard",repair_round=2))
        aliases=[c.kwargs["model"] for c in client.router.acompletion.call_args_list]
        self.assertEqual(aliases,[client.aliases["provider/premium"],client.aliases["provider/economy"]])
        self.assertEqual(client.budget.summary()["used_micro_usd"],600)

    async def test_paid_disabled_even_if_in_legacy_fallback(self):
        self.settings.llm_paid_enabled=False
        self.settings.builder_fallback_models="provider/premium,groq/test"
        client=LLMClient(self.settings)
        self.assertNotIn("provider/premium",client.aliases)
        self.assertIsNone(client.budget)

    async def test_token_limit_skips_model(self):
        self.settings.llm_model_token_limits_json='{"gemini/gemini-test":450}'
        client=LLMClient(self.settings)
        client.router.acompletion.return_value=response()
        await self.call(client,TokenUsage(stage="discovery"))
        self.assertEqual(client.router.acompletion.call_args.kwargs["model"],client.aliases["groq/test"])

    async def test_oversize_not_cooldown(self):
        client=LLMClient(self.settings)
        client.router.acompletion.side_effect=[ProviderError(429,"Request too large"),response()]
        await self.call(client,TokenUsage(stage="discovery"))
        self.assertNotIn("gemini/gemini-test",client.cooldowns)
        self.assertEqual(client.router.acompletion.call_count,2)

    async def test_budget_depleted_can_still_use_free(self):
        self.settings.llm_paid_budget_usd="0"
        client=LLMClient(self.settings)
        client.router.acompletion.return_value=response()
        await self.call(client,TokenUsage(stage="building",complexity="hard"))
        self.assertEqual(client.router.acompletion.call_args.kwargs["model"],client.aliases["gemini/gemini-test"])

    async def test_no_stage_never_uses_paid(self):
        client=LLMClient(self.settings)
        client.router.acompletion.side_effect=[ProviderError(401),ProviderError(404)]
        with self.assertRaises(LLMConfigurationError):
            await self.call(client,TokenUsage())
        self.assertEqual(client.budget.summary()["used_micro_usd"],0)

    async def test_paid_timeout_keeps_reservation(self):
        client=LLMClient(self.settings)
        client.router.acompletion.side_effect=[TimeoutError(),response()]
        await self.call(client,TokenUsage(stage="building",complexity="hard"))
        self.assertGreater(client.budget.summary()["used_micro_usd"],0)

    async def test_missing_usage_keeps_reservation(self):
        client=LLMClient(self.settings)
        client.router.acompletion.return_value=response(usage=False)
        await self.call(client,TokenUsage(stage="building",complexity="hard"))
        self.assertGreater(client.budget.summary()["used_micro_usd"],0)

    async def test_explicit_paid_budget_does_not_reset(self):
        self.settings.llm_paid_budget_usd="0"
        client=LLMClient(self.settings)
        client.router.acompletion.side_effect=[ProviderError(401),ProviderError(404)]
        with self.assertRaises(LLMBudgetExhausted):
            await self.call(client,TokenUsage(stage="building",complexity="hard"))

    def test_complexity_semantics(self):
        self.assertEqual(task_complexity(NS(description="Setup dependencies",rule_ids=[],files=["x"],dependencies=[])),"simple")
        self.assertEqual(task_complexity(NS(description="Implement transaction idempotency",rule_ids=["r"],files=["x"],dependencies=[])),"hard")

if __name__=="__main__":
    unittest.main(verbosity=2)
