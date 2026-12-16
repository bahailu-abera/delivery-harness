from typing import Any, Literal
from urllib.parse import urlsplit

from delivery_harness.communication.mcp_client import MCPClient
from delivery_harness.config import get_settings
from delivery_harness.models.contract import (
    WorldConfig,
    ReleaseRecord,
)


class WorldClient:

    def __init__(
        self,
        world: WorldConfig,
        role: Literal["factory", "app"] = "factory",
    ):
        self.world = world
        self.role = role

        url = urlsplit(world.mcp_url)
        expected = urlsplit(
            get_settings().simhours_base_url
        )

        if (
            url.scheme != "https"
            or url.netloc != expected.netloc
            or url.username
            or url.password
        ):
            raise ValueError("Unapproved world MCP URL")

        token = (
            world.factory_token
            if role == "factory"
            else world.app_token
        )

        self.client = MCPClient(
            url=world.mcp_url,
            token=token.get_secret_value(),
        )

    def require_factory(self):
        if self.role != "factory":
            raise PermissionError(
                "This operation requires the factory token"
            )

    async def list_tools(self):
        return await self.client.list_tools()

    async def call(
        self,
        tool: str,
        arguments: dict[str, Any] | None = None,
    ):
        return await self.client.call(
            tool,
            arguments,
        )

    async def view(self):
        self.require_factory()

        return await self.call("view")

    async def ask_person(
        self,
        persona_id: str,
        question: str,
    ):
        self.require_factory()

        if not question.strip():
            raise ValueError("Question cannot be empty")

        if len(question) > 500:
            raise ValueError(
                "Question exceeds 500 characters"
            )

        return await self.call(
            "ask_person",
            {
                "persona_id": persona_id,
                "question": question,
            },
        )

    async def practice_reset(self):
        self.require_factory()

        return await self.call("practice_reset")

    async def mark_build_complete(
        self,
        order_id: str,
        release: ReleaseRecord,
        transport: str = "relay",
    ):
        self.require_factory()

        payload = release.model_dump(
            exclude_none=True
        )

        if transport == "relay":
            payload.pop("webhook_url", None)
            payload.pop("endpoints", None)

        return await self.call(
            "mark_build_complete",
            {
                "order_id": order_id,
                "release": payload,
            },
        )

    async def report_change_live(
        self,
        order_id: str,
        version: str,
        commit_sha: str | None = None,
    ):
        self.require_factory()

        payload = {
            "order_id": order_id,
            "version": version,
        }

        if commit_sha:
            payload["commit_sha"] = commit_sha

        return await self.call(
            "report_change_live",
            payload,
        )
