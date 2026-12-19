"""Provider-independent LLM client; the harness owns ordered failover and retry."""
import asyncio
import hashlib
import json
import logging
import os
import random
import time
from collections import OrderedDict
from typing import TypeVar

import httpx
import litellm
from pydantic import BaseModel, ValidationError

from .registry import read_paid_models, read_token_limits, normalize, free_models
from .policy import STAGE_TASKS, route_candidates
from .budget import BudgetLedger, token_charge
from .schemas import TokenUsage
from .exceptions import (
    TemporaryLLMError, LLMConfigurationError, LLMBudgetExhausted, LLMOutputError,
)

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


class ModelRouter:
    def __init__(self, settings):
        self.settings = settings
        self.cooldowns = {}
        self.invalid_models = set()
        self.affinity = OrderedDict()
        self.affinity_limit = 512
        self.paid_specs = read_paid_models(
            getattr(settings, "llm_paid_models_json", "[]"), normalize,
        )
        self.token_limits = read_token_limits(
            getattr(settings, "llm_model_token_limits_json", "{}"), normalize,
        )
        self.paid = {}
        if getattr(settings, "llm_paid_enabled", False):
            for name, spec in self.paid_specs.items():
                if not os.getenv(spec.api_key_env):
                    logger.warning("Paid model disabled (missing key env): model=%s env=%s",
                                   name, spec.api_key_env)
                    continue
                self.paid[name] = spec
        self.budget = (
            BudgetLedger(settings.database_path, settings.llm_paid_budget_usd,
                         settings.llm_paid_stage_limits_json)
            if self.paid else None
        )
        self.free = free_models(settings, self.paid_specs)
        configured = list(dict.fromkeys([*self.free, *self.paid]))
        if not configured:
            raise ValueError("Configure LLM_FREE_MODELS or an enabled paid model")
        self.aliases = {
            model: "harness-" + hashlib.sha256(model.encode()).hexdigest()[:20]
            for model in configured
        }
        deployments = []
        for model in configured:
            params = {"model": model, "max_retries": 0}
            if model in self.paid:
                spec = self.paid[model]
                params["api_key"] = os.environ[spec.api_key_env]
                if spec.api_base:
                    params["api_base"] = spec.api_base
            elif model.startswith("gemini/") and settings.gemini_api_key:
                params["api_key"] = settings.gemini_api_key.get_secret_value()
            deployments.append({"model_name": self.aliases[model],
                                "litellm_params": params})
        # One deployment per alias; Router handles provider adaptation.
        # The outer loop owns retry, cooldown and fallbacks to avoid double retries.
        self.router = litellm.Router(
            model_list=deployments, num_retries=0,
            timeout=settings.llm_request_timeout,
            disable_cooldowns=True,
            cache_responses=False,
        )
        logger.info("LiteLLM configured: models=%s paid=%s", configured, list(self.paid))
        if self.budget:
            logger.info("Paid API budget: %s", self.budget.summary())

    def _policy_candidates(self, usage=None):
        if usage is None:
            return list(self.free)
        task = usage.task_type or STAGE_TASKS.get(usage.stage)
        free = self.free
        if task == "debugging" and free and usage.rotation:
            pos = usage.rotation % len(free)
            free = free[pos:] + free[:pos]
        return route_candidates(free, self.paid, task_type=task,
                                complexity=usage.complexity,
                                attempt=usage.task_attempt,
                                repair_round=usage.repair_round)

    def _affinity_key(self, usage, policy):
        # Never share preference across orders/runs. A changed policy (e.g.
        # hard vs simple work, or explicit escalation) may choose a new tier.
        if usage is None or not usage.run_id or not usage.order_id:
            return None
        scope = usage.stage or usage.task_type
        if not scope:
            return None
        return (usage.run_id, usage.order_id, scope, usage.task_type,
                usage.task_id if scope in {"building", "repair"} else None,
                usage.complexity, tuple(policy))

    def candidates(self, usage=None):
        policy = self._policy_candidates(usage)
        if usage is not None and usage.stage in {"building", "repair"}:
            # Real operation failures override model affinity. Try the same
            # model once with feedback, then demote repeatedly rejected models.
            rejected = usage.rejected_models
            if rejected:
                last = usage.last_rejected_model
                if last in policy and rejected.get(last) == 1:
                    policy = [last] + [m for m in policy if m != last]
                return sorted(policy, key=lambda m: rejected.get(m, 0) >= 2)
            if usage.task_attempt > 0:
                return policy
        key = self._affinity_key(usage, policy)
        preferred = self.affinity.get(key) if key is not None else None
        if preferred in policy:
            # Execution still checks cooldown, eligibility and budget.
            return [preferred] + [model for model in policy if model != preferred]
        return policy

    def _remember_success(self, usage, candidate):
        key = self._affinity_key(usage, self._policy_candidates(usage))
        if key is not None:
            previous = self.affinity.get(key)
            self.affinity[key] = candidate
            self.affinity.move_to_end(key)
            while len(self.affinity) > self.affinity_limit:
                self.affinity.popitem(last=False)
            if previous != candidate:
                logger.info("LLM affinity set: stage=%s model=%s previous=%s",
                            usage.stage, candidate, previous)

    @staticmethod
    def estimate_input(candidate, messages):
        try:
            count = litellm.token_counter(model=candidate, messages=messages)
            if type(count) is int and count > 0:
                return count
        except Exception:
            pass
        return len(json.dumps(messages, ensure_ascii=False).encode("utf-8")) + 128

    @staticmethod
    def reserve_input(messages):
        # Deliberately conservative byte-based text estimate + framing margin.
        # Not a provider-guaranteed tokenizer bound.
        return len(json.dumps(messages, ensure_ascii=False).encode("utf-8")) + 512

    @staticmethod
    def failure_kind(exc):
        status = getattr(exc, "status_code", None)
        if isinstance(exc, (TimeoutError, httpx.TransportError)) or type(exc).__name__ in {"Timeout", "APIConnectionError", "ServiceUnavailableError"}:
            return "temporary", status
        if status == 429:
            detail = str(exc).casefold()
            if "request too large" in detail or "reduce your message size" in detail:
                return "request_size", status
        if status in {408, 409, 425, 429} or (
            isinstance(status, int) and 500 <= status <= 599
        ):
            return "temporary", status
        if status in {401, 402, 403, 404}:
            return "configuration", status
        if status in {400, 413, 422}:
            return "request", status
        # Don't retry arbitrary programming defects as provider outages.
        return "unknown", status

    @staticmethod
    def retry_after(exc):
        response = getattr(exc, "response", None)
        headers = getattr(response, "headers", {}) or {}
        try:
            return max(0.0, float(headers.get("retry-after", 0)))
        except (ValueError, TypeError):
            return 0.0

    async def generate(
        self, *, system_prompt: str, data: dict, schema: type[T],
        usage: TokenUsage, max_output_tokens: int = 8192,
        role: str | None = None,
        allow_output_shrink: bool = False,
    ) -> T:
        candidates = self.candidates(usage)
        logger.info("LLM routing: stage=%s task=%s complexity=%s attempt=%s candidates=%s",
                    usage.stage, usage.task_id, usage.complexity, usage.task_attempt, candidates)
        if not candidates:
            raise LLMConfigurationError("No models configured for stage")
        schema_text = json.dumps(schema.model_json_schema(), ensure_ascii=False)
        messages = [
            {"role": "system", "content": system_prompt + (
                "\nReturn exactly one JSON object, no code fences or prose. "
                "It must conform to this JSON Schema:\n" + schema_text
            )},
            {"role": "user", "content": json.dumps(data, ensure_ascii=False, default=str)},
        ]
        temporary = False
        output_invalid = False
        budget_blocked = False
        size_blocked = False
        attempts = self.settings.llm_attempts_per_model
        correction = []
        for candidate in candidates:
            if candidate in self.invalid_models:
                continue
            if self.cooldowns.get(candidate, 0) > time.monotonic():
                temporary = True
                logger.info("LLM model cooling down: model=%s", candidate)
                continue
            # JSON mode on providers reporting support; schema is always validated locally.
            try:
                supported = litellm.get_supported_openai_params(model=candidate) or []
            except Exception:
                # Model metadata may lag a newly released model. Local validation
                # still applies even without a provider JSON-mode capability hint.
                supported = []
            params = {"response_format": {"type": "json_object"}} if "response_format" in supported else {}
            paid_spec = self.paid.get(candidate)
            candidate_attempts = 1 if paid_spec else attempts
            for attempt in range(1, candidate_attempts + 1):
                request_messages = messages + correction
                limit = self.token_limits.get(candidate)
                output_limit = max_output_tokens
                if limit is not None:
                    input_count = self.estimate_input(candidate, request_messages)
                    if allow_output_shrink and not paid_spec:
                        # Try bounded smaller responses on constrained free
                        # providers. Invalid/truncated JSON still fails validation.
                        remaining = limit - input_count - 128
                        if remaining >= 2048:
                            output_limit = min(max_output_tokens, remaining)
                    estimated = input_count + output_limit
                    if estimated > limit:
                        size_blocked = True
                        logger.info("LLM request exceeds configured token limit: model=%s estimated=%d limit=%d",
                                    candidate, estimated, limit)
                        break
                    if output_limit < max_output_tokens:
                        logger.info("LLM adjusted output allowance: model=%s output=%d", candidate, output_limit)
                reservation = None
                if paid_spec:
                    input_estimate = self.reserve_input(request_messages)
                    amount = token_charge(input_estimate, max_output_tokens,
                                          paid_spec.input_price, paid_spec.output_price)
                    # Synchronous tiny SQLite transaction: reserve before network call.
                    reservation = self.budget.reserve(
                        run_id=usage.run_id, order_id=usage.order_id,
                        stage=usage.stage or usage.task_type or "unclassified", task_id=usage.task_id, model=candidate,
                        input_estimate=input_estimate, output_limit=max_output_tokens,
                        amount=amount,
                    )
                    if reservation is None:
                        budget_blocked = True
                        logger.warning("Paid model skipped: budget limit stage=%s model=%s",
                                       usage.stage, candidate)
                        break
                    logger.info("Paid API reserved: stage=%s model=%s micro_usd=%d",
                                usage.stage, candidate, amount)
                logger.info("LLM request: model=%s attempt=%d/%d role=%s",
                            candidate, attempt, candidate_attempts, role or usage.role or "builder")
                try:
                    async with asyncio.timeout(self.settings.llm_request_timeout + 5):
                        response = await self.router.acompletion(
                            model=self.aliases[candidate], messages=request_messages,
                            max_tokens=output_limit, **params,
                        )
                except asyncio.CancelledError:
                    if reservation:
                        self.budget.uncertain(reservation, "cancelled")
                    raise
                except Exception as exc:
                    if reservation:
                        self.budget.uncertain(reservation, type(exc).__name__)
                    kind, code = self.failure_kind(exc)
                    if kind == "unknown":
                        # Preserve the type, not provider messages containing request data.
                        raise RuntimeError(f"Unexpected LiteLLM error: {type(exc).__name__}") from None
                    usage.calls += 1
                    usage.complete = False
                    logger.warning("LLM call failed: model=%s code=%s category=%s",
                                   candidate, code, kind)
                    if kind == "configuration":
                        if code in {401, 402, 403, 404}:
                            self.invalid_models.add(candidate)
                        break
                    if kind in {"request", "request_size"}:
                        size_blocked |= kind == "request_size"
                        # Context and schema incompatibility can be model-specific.
                        break
                    temporary = True
                    retry_after = self.retry_after(exc)
                    if code == 429 or retry_after > 15 or attempt == candidate_attempts:
                        self.cooldowns[candidate] = time.monotonic() + max(
                            self.settings.llm_cooldown_seconds, retry_after
                        )
                        break
                    await asyncio.sleep(max(retry_after, min(15, 2 ** attempt + random.random())))
                    continue
                metadata = getattr(response, "usage", None)
                if reservation:
                    input_actual = getattr(metadata, "prompt_tokens", None)
                    output_actual = getattr(metadata, "completion_tokens", None)
                    if (type(input_actual) is int and input_actual >= 0
                            and type(output_actual) is int and output_actual >= 0):
                        charge = token_charge(input_actual, output_actual,
                                              paid_spec.input_price, paid_spec.output_price)
                        self.budget.settle(reservation, charge, input_actual, output_actual)
                        if charge > amount:
                            logger.error("Paid usage exceeded estimate: model=%s reserved=%d charged=%d",
                                         candidate, amount, charge)
                    else:
                        self.budget.uncertain(reservation, "missing_usage")
                    logger.info("Paid API budget after call: %s", self.budget.summary())
                usage.add(metadata)
                if candidate not in usage.models:
                    usage.models.append(candidate)
                try:
                    content = response.choices[0].message.content
                    if not isinstance(content, str) or not content.strip():
                        raise LLMOutputError("Empty model response")
                    result = schema.model_validate_json(content)
                except (ValidationError, LLMOutputError, IndexError):
                    output_invalid = True
                    logger.warning("LLM output rejected: model=%s schema=%s",
                                   candidate, schema.__name__)
                    correction = [{"role": "user", "content":
                                   "Previous output was invalid. Return a complete JSON object "
                                   "matching the provided schema, including every required field."}]
                    continue
                self.cooldowns.pop(candidate, None)
                usage.last_model = candidate
                # BuilderAction schema success is not an accepted edit.
                # Only the caller can confirm a safely applied batch.
                if usage.stage not in {"building", "repair"}:
                    self._remember_success(usage, candidate)
                logger.info("LLM request completed: model=%s schema=%s", candidate, schema.__name__)
                return result
            logger.info("Trying next configured LLM after %s", candidate)

        if temporary:
            raise TemporaryLLMError("No configured model currently available")
        if budget_blocked:
            raise LLMBudgetExhausted("Paid model budget unavailable; no eligible free model succeeded")
        if output_invalid:
            raise LLMOutputError("Configured models did not produce valid structured output")
        if size_blocked:
            raise LLMConfigurationError("No usable model can fit the request; inspect token limits")
        raise LLMConfigurationError("No usable LLM candidate; inspect model configuration and permissions")

    async def close(self):
        # No provider-specific Gemini SDK client to close. Router owns provider clients.
        close = getattr(self.router, "aclose", None)
        if callable(close):
            await close()
