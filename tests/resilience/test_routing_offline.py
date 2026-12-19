"""No network, credentials or Sim Hours calls. Run as a standalone script."""
import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
src = Path(__file__).resolve().parents[2] / "src/delivery_harness/agents/llm.py"
fake = types.ModuleType("litellm")
fake.get_supported_openai_params = lambda **kw: ["response_format"]
fake.Router = lambda **kw: NS(acompletion=AsyncMock())
with patch.dict(sys.modules, {"litellm": fake}):
    spec = importlib.util.spec_from_file_location("routing_under_test", src)
    llm = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = llm
    spec.loader.exec_module(llm)


class Result(BaseModel):
    success: bool


class ProviderError(Exception):
    def __init__(self, status):
        self.status_code = status


def response(content):
    return NS(choices=[NS(message=NS(content=content))],
              usage=NS(prompt_tokens=5, completion_tokens=3))


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.settings = NS(
            gemini_api_key=None, builder_model="gemini-test",
            examiner_model="gemini-test", builder_fallback_models="openai/test",
            examiner_fallback_models="anthropic/test", repair_models="groq/test",
            llm_request_timeout=10, llm_attempts_per_model=2, llm_cooldown_seconds=60,
        )
        self.client = llm.LLMClient(self.settings)

    async def call(self, usage=None):
        return await self.client.generate("gemini-test", "test", {}, Result,
                                          usage or llm.TokenUsage())

    async def test_builder_request_adapts_to_combined_token_limit(self):
        model = "gemini/gemini-test"
        self.client.token_limits[model] = 8000
        self.client.estimate_input = lambda candidate, messages: 3000
        self.client.router.acompletion.return_value = response('{"success":true}')
        result = await self.client.generate("gemini-test", "test", {}, Result,
                    llm.TokenUsage(), max_output_tokens=16384, allow_output_shrink=True)
        self.assertTrue(result.success)
        self.assertEqual(self.client.router.acompletion.call_args.kwargs["max_tokens"], 4872)

    async def test_transient_retry_then_fallback(self):
        self.client.router.acompletion.side_effect = [
            ProviderError(503), ProviderError(503), response('{"success":true}')
        ]
        usage = llm.TokenUsage()
        with patch.object(llm.asyncio, "sleep", new=AsyncMock()):
            self.assertTrue((await self.call(usage)).success)
        aliases = [c.kwargs["model"] for c in self.client.router.acompletion.call_args_list]
        self.assertEqual(aliases, [self.client.aliases["gemini/gemini-test"]] * 2
                         + [self.client.aliases["openai/test"]])
        self.assertEqual(usage.models, ["openai/test"])
        self.assertFalse(usage.complete)

    async def test_429_skips_to_fallback_and_cools_down(self):
        self.client.router.acompletion.side_effect = [
            ProviderError(429), response('{"success":true}'), response('{"success":true}')
        ]
        await self.call()
        await self.call()
        aliases = [c.kwargs["model"] for c in self.client.router.acompletion.call_args_list]
        self.assertEqual(aliases, [self.client.aliases["gemini/gemini-test"]]
                         + [self.client.aliases["openai/test"]] * 2)

    async def test_all_unavailable(self):
        self.client.router.acompletion.side_effect = [
            ProviderError(429), ProviderError(503), ProviderError(503)
        ]
        with patch.object(llm.asyncio, "sleep", new=AsyncMock()):
            with self.assertRaises(llm.TemporaryLLMError):
                await self.call()

    async def test_invalid_output_does_not_pass(self):
        self.client.router.acompletion.side_effect = [
            response("{}"), response("not JSON"), response('{"success":true}')
        ]
        self.assertTrue((await self.call()).success)
        self.assertEqual(self.client.router.acompletion.call_count, 3)

    async def test_bad_credentials_fail_over_without_retry(self):
        self.client.router.acompletion.side_effect = [
            ProviderError(401), response('{"success":true}')
        ]
        self.assertTrue((await self.call()).success)
        self.assertEqual(self.client.router.acompletion.call_count, 2)

    async def test_all_configuration_errors_are_not_transient(self):
        self.client.router.acompletion.side_effect = [ProviderError(401), ProviderError(404)]
        with self.assertRaises(llm.LLMConfigurationError):
            await self.call()

    async def test_examiner_and_repair_preferences(self):
        self.assertEqual(self.client.candidates("gemini-test", "examiner"),
                         ["gemini/gemini-test", "anthropic/test"])
        self.assertEqual(self.client.candidates("gemini-test", "repair")[0], "groq/test")
        self.assertEqual(self.client.candidates("gemini-test", "repair", 1)[0],
                         "gemini/gemini-test")


if __name__ == "__main__":
    unittest.main(verbosity=2)
