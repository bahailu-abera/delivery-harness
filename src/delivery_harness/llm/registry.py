"""Pure routing rules: no network calls, no scenario-specific names."""
import json
import re
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import urlsplit



@dataclass(frozen=True)
class PaidModel:
    model: str
    tier: str
    api_key_env: str
    input_price: Decimal
    output_price: Decimal
    api_base: str | None = None


def read_paid_models(raw, normalize):
    entries = json.loads(raw)
    if not isinstance(entries, list):
        raise ValueError("Paid models must be a JSON list")
    result = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Paid model entries must be objects")
        model = entry["model"]
        if not isinstance(model, str) or "/" not in model:
            raise ValueError("Paid model must be provider/model")
        model = normalize(model)
        tier = entry.get("tier")
        if tier not in {"economy", "premium"}:
            raise ValueError("Paid tier must be economy or premium")
        key_env = entry["api_key_env"]
        # Separate paid credential namespace prevents accidental use by
        # legacy free candidates that use provider-default environment keys.
        if not isinstance(key_env, str) or not re.fullmatch(r"LLM_PAID_[A-Z0-9_]+_KEY", key_env):
            raise ValueError("Paid key env must be LLM_PAID_<NAME>_KEY")
        input_price = Decimal(str(entry["input_usd_per_million"]))
        output_price = Decimal(str(entry["output_usd_per_million"]))
        if any(not p.is_finite() or p <= 0 for p in (input_price,output_price)):
            raise ValueError("Paid input/output prices must be positive and finite")
        base = entry.get("api_base")
        if base is not None:
            parsed = urlsplit(base)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
                raise ValueError("Paid API base must be HTTPS without inline credentials")
        if model in result:
            raise ValueError("Duplicate paid model")
        result[model] = PaidModel(model,tier,key_env,input_price,output_price,base)
    return result


def read_token_limits(raw, normalize):
    limits = json.loads(raw)
    if not isinstance(limits, dict):
        raise ValueError("Model token limits must be a JSON object")
    result = {}
    for name, limit in limits.items():
        if type(limit) is not int or limit <= 0:
            raise ValueError("Token limits must be positive integers")
        result[normalize(name)] = limit
    return result



def normalize(model):
    model = model.strip().removeprefix("models/")
    return model if "/" in model else f"gemini/{model}"


def free_models(settings, paid_specs):
    """An explicit model registry replaces all stage-specific model lists."""
    import os
    raw = os.getenv("LLM_FREE_MODELS")
    if raw is None:
        # Migration compatibility: collect only Gemini entries from older settings.
        raw = ",".join(str(getattr(settings, key, "") or "") for key in (
            "builder_model", "builder_fallback_models", "examiner_model",
            "examiner_fallback_models", "repair_models",
        ))
    names = list(dict.fromkeys(normalize(s) for s in raw.split(",") if s.strip()))
    if os.getenv("LLM_FREE_MODELS") is not None and any(
        not name.startswith("gemini/") for name in names
    ):
        raise ValueError("LLM_FREE_MODELS accepts Gemini models only")
    return [name for name in names
            if name.startswith("gemini/") and name not in paid_specs]
