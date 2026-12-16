import asyncio
import json
import logging

from dataclasses import dataclass
from typing import TypeVar

from google import genai
from google.genai import types, errors

from pydantic import BaseModel


logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)


@dataclass
class TokenUsage:

    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0
    complete: bool = True

    def add(self, metadata):

        self.calls += 1

        if metadata is None:
            self.complete = False
            return

        prompt = getattr(
            metadata,
            "prompt_token_count",
            None,
        )

        candidates = getattr(
            metadata,
            "candidates_token_count",
            None,
        )

        thoughts = getattr(
            metadata,
            "thoughts_token_count",
            0,
        ) or 0

        if prompt is None or candidates is None:
            self.complete = False

        self.input_tokens += prompt or 0

        self.output_tokens += (
            (candidates or 0) + thoughts
        )


class LLMClient:

    def __init__(self, settings):

        self.settings = settings

        if settings.llm_provider != "gemini":
            raise ValueError(
                "Unsupported LLM provider"
            )

        if not settings.gemini_api_key:
            raise ValueError(
                "Gemini API key missing"
            )

        self.client = genai.Client(
            api_key=(
                settings.gemini_api_key
                .get_secret_value()
            ),
        )

    async def generate(
        self,
        model: str,
        system_prompt: str,
        data: dict,
        schema: type[T],
        usage: TokenUsage,
        max_output_tokens: int = 8192,
    ) -> T:

        max_attempts = 4

        retryable_codes = {
            408,
            429,
            500,
            502,
            503,
            504,
        }

        contents = json.dumps(
            data,
            ensure_ascii=False,
            default=str,
        )

        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            response_mime_type="application/json",
            response_schema=schema,
            max_output_tokens=max_output_tokens,
        )

        for attempt in range(1, max_attempts + 1):

            logger.info(
                "LLM request: model=%s attempt=%d/%d",
                model,
                attempt,
                max_attempts,
            )

            try:

                async with asyncio.timeout(120):

                    response = (
                        await self.client.aio.models
                        .generate_content(
                            model=model,
                            contents=contents,
                            config=config,
                        )
                    )

            except errors.APIError as exc:

                usage.complete = False

                code = getattr(exc, "code", None)

                if (
                    code not in retryable_codes
                    or attempt == max_attempts
                ):
                    raise

                delay = min(
                    2 ** attempt,
                    15,
                )

                logger.warning(
                    "Temporary LLM error: "
                    "model=%s code=%s retry_in=%ds",
                    model,
                    code,
                    delay,
                )

                await asyncio.sleep(delay)

                continue

            except TimeoutError:

                usage.complete = False

                if attempt == max_attempts:
                    raise

                delay = min(
                    2 ** attempt,
                    15,
                )

                logger.warning(
                    "LLM timeout: "
                    "model=%s retry_in=%ds",
                    model,
                    delay,
                )

                await asyncio.sleep(delay)

                continue

            usage.add(
                response.usage_metadata
            )

            if not response.text:

                raise RuntimeError(
                    "LLM returned an empty response"
                )

            result = schema.model_validate_json(
                response.text
            )

            logger.info(
                "LLM request completed: model=%s",
                model,
            )

            return result

        raise RuntimeError(
            "LLM retry limit exhausted"
        )

    async def close(self):

        await self.client.aio.aclose()

        self.client.close()
