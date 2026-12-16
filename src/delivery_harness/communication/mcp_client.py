import json

from contextlib import asynccontextmanager

import httpx

from mcp import ClientSession

from mcp.client.streamable_http import (
    streamable_http_client,
)

from mcp.types import CallToolResult


class MCPToolError(RuntimeError):
    pass


class MCPClient:

    def __init__(
        self,
        url: str,
        token: str,
        timeout: float = 60,
    ):
        self.url = url
        self.token = token
        self.timeout = timeout

    @asynccontextmanager
    async def connect(self):

        async with httpx.AsyncClient(
            headers={
                "Authorization": f"Bearer {self.token}",
            },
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
    def decode_result(
        result: CallToolResult,
    ):

        if result.is_error:
            raise MCPToolError(
                "Remote MCP tool failed"
            )

        if result.structured_content is not None:
            return result.structured_content

        values = []

        for content in result.content:

            if getattr(content, "type", None) != "text":
                continue

            try:
                values.append(
                    json.loads(content.text)
                )

            except json.JSONDecodeError:
                values.append(content.text)

        if len(values) == 1:
            return values[0]

        if values:
            return values

        return {}

    async def call(
        self,
        name: str,
        arguments: dict | None = None,
    ):

        async with self.connect() as session:

            result = await session.call_tool(
                name,
                arguments=arguments or {},
            )

            return self.decode_result(result)

    async def list_tools(self) -> list[dict]:

        async with self.connect() as session:

            result = await session.list_tools()

            return [
                tool.model_dump(
                    mode="json",
                    by_alias=True,
                    exclude_none=True,
                )
                for tool in result.tools
            ]
