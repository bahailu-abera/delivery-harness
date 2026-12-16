import json
from contextlib import asynccontextmanager
from typing import Any

import httpx

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult


class MCPToolError(RuntimeError):
    pass


class MCPClient:

    def __init__(
        self,
        url: str,
        token: str,
        timeout: int = 60,
    ):
        self.url = url
        self.token = token
        self.timeout = timeout

    @asynccontextmanager
    async def connect(self):
        headers = {
            "Authorization": f"Bearer {self.token}",
        }

        async with httpx.AsyncClient(
            headers=headers,
            timeout=httpx.Timeout(self.timeout),
            follow_redirects=False,
        ) as http_client:

            async with streamable_http_client(
                self.url,
                http_client=http_client,
            ) as (read, write):

                async with ClientSession(
                    read,
                    write,
                ) as session:

                    await session.initialize()

                    yield session

    @staticmethod
    def decode_result(result: CallToolResult) -> Any:

        if result.is_error:
            raise MCPToolError("Remote MCP tool failed")

        if result.structured_content is not None:
            return result.structured_content

        texts = [
            item.text
            for item in result.content
            if item.type == "text"
        ]

        if not texts:
            return None

        if len(texts) == 1:
            try:
                return json.loads(texts[0])

            except json.JSONDecodeError:
                return texts[0]

        decoded = []

        for text in texts:
            try:
                decoded.append(json.loads(text))

            except json.JSONDecodeError:
                decoded.append(text)

        return decoded

    async def call(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> Any:

        async with self.connect() as session:

            result = await session.call_tool(
                name,
                arguments=arguments or {},
            )

            return self.decode_result(result)

    async def list_tools(self) -> list[dict[str, Any]]:

        tools = []
        cursor = None

        async with self.connect() as session:

            while True:

                result = await session.list_tools(
                    cursor=cursor,
                )

                tools.extend(
                    tool.model_dump(
                        mode="json",
                        by_alias=True,
                        exclude_none=True,
                    )
                    for tool in result.tools
                )

                cursor = result.next_cursor

                if not cursor:
                    break

        return tools
