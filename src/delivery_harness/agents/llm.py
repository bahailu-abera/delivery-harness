import asyncio
import json
from dataclasses import dataclass
from typing import TypeVar

from google import genai
from google.genai import types

from pydantic import BaseModel

from delivery_harness.config import Settings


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

        prompt_tokens = metadata.prompt_token_count
        output_tokens = metadata.candidates_token_count
        thought_tokens = getattr(
            metadata,
            "thoughts_token_count",
            None,
        )

        if prompt_tokens is None or output_tokens is None:
            self.complete = False

        self.input_tokens += prompt_tokens or 0

        self.output_tokens += (
            (output_tokens or 0)
            + (thought_tokens or 0)
        )


class LLMClient:

    def __init__(self, settings: Settings):

        if settings.llm_provider != "gemini":
            raise ValueError(
                "Unsupported LLM provider"
            )

        if not settings.gemini_api_key:
            raise ValueError(
                "GEMINI_API_KEY is missing"
            )

        self.client = genai.Client(
            api_key=(
                settings.gemini_api_key
                .get_secret_value()
            )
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

        async with asyncio.timeout(120):

            response = (
                await self.client.aio.models.generate_content(
                    model=model,
                    contents=json.dumps(
                        data,
                        ensure_ascii=False,
                        default=str,
                    ),
                    config=types.GenerateContentConfig(
                        system_instruction=system_prompt,
                        response_mime_type="application/json",
                        response_schema=schema,
                        max_output_tokens=max_output_tokens,
                    ),
                )
            )

        usage.add(response.usage_metadata)

        if not response.text:
            raise RuntimeError(
                "LLM returned an empty response"
            )

        return schema.model_validate_json(
            response.text
        )

    async def close(self):
        await self.client.aio.aclose()
        self.client.close()
