import asyncio
import logging
from typing import Any
import json

from pydantic import ValidationError

from delivery_harness.communication.mcp_client import (
    MCPClient,
)
from delivery_harness.communication.factory_contract import (
    FactoryContract,
)
from delivery_harness.config import Settings
from delivery_harness.models.contract import WebhookEvent


logger = logging.getLogger(__name__)


class RelayClient:

    def __init__(
        self,
        settings: Settings,
        contract: FactoryContract,
    ):
        if settings.simhours_relay_key is None:
            raise ValueError("SIMHOURS_RELAY_KEY is missing")

        self.contract = contract

        self.client = MCPClient(
            url=settings.relay_url,
            token=settings.simhours_relay_key.get_secret_value(),
        )

        self.db = contract.db
        self.pending = set()

    async def call(self, session, name, arguments):

        result = await session.call_tool(
            name,
            arguments=arguments,
        )

        return self.client.decode_result(result)

    async def reply(
        self,
        session,
        message_id,
        response,
    ):
        return await self.call(
            session,
            "endpoint_reply",
            {
                "message_id": message_id,
                **response,
            },
        )

    async def parse_item(
        self,
        item: dict[str, Any],
    ) -> dict:

        kind = item["kind"]

        if kind == "health":
            return await self.contract.dispatch(
                "describe",
                {},
            )

        if kind == "call":
            tool = item.get("tool")
            arguments = item.get("args", {})

            if tool == "submit_order":
                world = arguments.get("world", {})

                logger.info(
                    "World configuration fields: %s",
                    list(world.keys()) if isinstance(world, dict) else [],
                )

            if not isinstance(tool, str):
                raise ValueError(
                    "Invalid Relay tool name"
                )

            if not isinstance(arguments, dict):
                raise ValueError(
                    "Invalid Relay tool arguments"
                )

            logger.info(
                "Factory tool received: %s, argument_keys=%s",
                tool,
                list(arguments.keys()),
            )

            return await self.contract.dispatch(
                tool,
                arguments,
                run_id=item.get("run_id") or None,
            )

        if kind == "webhook":
            # Provisional webhook envelope mapping.
            payload = item.get("payload", item)

            event = WebhookEvent.model_validate(
                payload
            )

            return await self.contract.router.webhook(
                event=event,
                message_id=item["message_id"],
                product_id=item.get("product_id"),
                run_id=item.get("run_id"),
            )

        if kind == "probe":
            # The guide does not specify its reply schema.
            raise NotImplementedError(
                "Probe envelope requires confirmation"
            )

        raise ValueError("Unsupported Relay item kind")

    async def handle_item(
        self,
        session,
        item,
    ):
        message_id = item["message_id"]

        existing = await self.db.fetchone(
            """
            SELECT response_json
            FROM relay_messages
            WHERE message_id = ?
            """,
            (message_id,),
        )

        if existing:
            await self.reply(
                session,
                message_id,
                json.loads(existing["response_json"]),
            )
            return

        try:
            output = await self.parse_item(item)
            response = {"output": output}

        except ValidationError as exc:
            logger.error(
                "Validation failed for tool=%s: %s",
                item.get("tool"),
                exc.errors(
                    include_input=False,
                    include_context=False,
                    include_url=False,
                ),
            )
            response = {
                "error": {"code": "invalid_arguments"}
            }

        except (ValueError, NotImplementedError):
            logger.warning(
                "Unsupported or invalid Relay item: %s",
                message_id,
            )

            response = {
                "error": {"code": "invalid_request"}
            }

        except Exception as exc:
            logger.error(
                "Relay handler failed: %s",
                type(exc).__name__,
            )

            response = {
                "error": {"code": "internal_error"}
            }

        await self.db.execute(
            """
            INSERT OR IGNORE INTO relay_messages (
                message_id,
                response_json
            )
            VALUES (?, ?)
            """,
            (
                message_id,
                json.dumps(response),
            ),
        )
        
        logger.info(
            "Factory response: tool=%s outcome=%s",
            item.get("tool"),
            response.get("error", "success"),
        )

        result = await self.reply(
            session,
            message_id,
            response,
        )

        logger.info(
            "Relay reply %s: %s",
            message_id,
            result.get("status"),
        )

    async def run(self):

        while True:

            try:
                async with self.client.connect() as poll_session:

                    async with self.client.connect() as reply_session:

                        logger.info(
                            "Connected to Sim Hours Relay "
                            "with separate poll and reply sessions"
                        )

                        async with asyncio.TaskGroup() as group:

                            while True:

                                result = await self.call(
                                    poll_session,
                                    "endpoint_inbox_next",
                                    {"wait_s": 20},
                                )

                                item = result.get("item")

                                if item is None:
                                    continue

                                message_id = item["message_id"]

                                if message_id in self.pending:
                                    continue

                                self.pending.add(message_id)

                                logger.info(
                                    "Received Relay item: "
                                    "kind=%s tool=%s deadline_ms=%s",
                                    item.get("kind"),
                                    item.get("tool"),
                                    item.get("deadline_ms"),
                                )

                                async def process(
                                    current=item,
                                    current_id=message_id,
                                ):
                                    try:
                                        ack = await self.call(
                                            reply_session,
                                            "endpoint_inbox_ack",
                                            {
                                                "message_id": current_id
                                            },
                                        )

                                        if not ack.get("acked"):
                                            logger.warning(
                                                "Acknowledgement failed: %s",
                                                current_id,
                                            )
                                            return

                                        await self.handle_item(
                                            reply_session,
                                            current,
                                        )

                                    except asyncio.CancelledError:
                                        raise

                                    except Exception as exc:
                                        logger.error(
                                            "Message processing failed: %s %s",
                                            current_id,
                                            type(exc).__name__,
                                        )

                                    finally:
                                        self.pending.discard(
                                            current_id
                                        )

                                group.create_task(process())

            except asyncio.CancelledError:
                raise

            except Exception:
                logger.exception(
                    "Relay disconnected; reconnecting"
                )

                await asyncio.sleep(1)

    async def send_webhook(
        self,
        run_id: str,
        webhook_id: str,
        event_type: str,
        data: dict[str, Any],
        in_reply_to: str | None = None,
    ):
        arguments = {
            "run_id": run_id,
            "webhook_id": webhook_id,
            "type": event_type,
            "data": data,
        }

        if in_reply_to is not None:
            arguments["in_reply_to"] = in_reply_to

        return await self.client.call(
            "run_webhook_send",
            arguments,
        )
