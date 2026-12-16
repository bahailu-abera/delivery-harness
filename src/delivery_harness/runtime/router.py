import logging

import httpx

from delivery_harness.models.contract import (
    DeliverRequest,
    DeliverResponse,
)

from delivery_harness.storage.database import Database


logger = logging.getLogger(__name__)


class RuntimeRouter:

    def __init__(
        self,
        database: Database,
        timeout: int = 45,
    ):

        self.db = database

        self.client = httpx.AsyncClient(
            timeout=timeout,
            trust_env=False,
            follow_redirects=False,
        )

    async def active_release(
        self,
        product_id: str,
    ):

        return await self.db.fetchone(
            """
            SELECT
                r.product_id,
                r.version,
                r.instance_id,
                r.internal_url
            FROM products p
            JOIN releases r
              ON r.product_id = p.product_id
             AND r.version = p.active_version
            WHERE p.product_id = ?
              AND r.status = 'live'
            """,
            (product_id,),
        )

    async def deliver(
        self,
        request: DeliverRequest,
    ) -> DeliverResponse:

        release = await self.active_release(
            request.product_id
        )

        if release is None:

            return DeliverResponse(
                request_id=request.request_id,
                status="rejected",
                summary="Product is not live",
            )

        response = await self.client.post(
            release["internal_url"] + "/deliver",
            json=request.model_dump(mode="json"),
        )

        response.raise_for_status()

        result = DeliverResponse.model_validate(
            response.json()
        )

        if result.request_id != request.request_id:

            raise RuntimeError(
                "Product returned incorrect request ID"
            )

        result = result.model_copy(
            update={
                "served_by_version": release["version"],
            }
        )

        logger.info(
            "Delivery routed: product=%s "
            "request=%s version=%s status=%s",
            request.product_id,
            request.request_id,
            release["version"],
            result.status,
        )

        return result

    async def webhook(
        self,
        run_id: str,
        event,
    ):

        order = await self.db.fetchone(
            """
            SELECT product_id
            FROM orders
            WHERE run_id = ?
            ORDER BY created_at DESC, rowid DESC
            LIMIT 1
            """,
            (run_id,),
        )

        if order is None:
            raise RuntimeError(
                "Unknown webhook run"
            )

        release = await self.active_release(
            order["product_id"]
        )

        if release is None:
            raise RuntimeError(
                "Webhook product is not live"
            )

        payload = (
            event.model_dump(mode="json")
            if hasattr(event, "model_dump")
            else event
        )

        response = await self.client.post(
            release["internal_url"] + "/webhooks",
            json=payload,
        )

        response.raise_for_status()

        return {"received": True}

    async def close(self):

        await self.client.aclose()
