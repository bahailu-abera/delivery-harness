import asyncio
import json
from urllib.parse import urlsplit

from delivery_harness.config import get_settings
from delivery_harness.storage.database import Database
from delivery_harness.models.contract import (
    SubmitOrderRequest,
    SubmitOrderResponse,
    OrderStatusResponse,
)


class OrderManager:

    def __init__(self, database: Database):
        self.db = database
        self.available = asyncio.Event()

    @staticmethod
    def serialize_order(order: SubmitOrderRequest) -> str:

        payload = order.model_dump(mode="json")

        # SecretStr normally serializes as **********.
        # Preserve actual run credentials for the worker.
        for field in (
            "factory_token",
            "app_token",
            "webhook_secret",
            "inbound_secret",
        ):
            secret = getattr(order.world, field)

            payload["world"][field] = (
                secret.get_secret_value()
                if secret is not None
                else None
            )

        return json.dumps(payload)

    @staticmethod
    def is_runnable(order: SubmitOrderRequest) -> bool:

        url = urlsplit(order.world.mcp_url)

        expected = urlsplit(
            get_settings().simhours_base_url
        )

        return (
            url.scheme == "https"
            and url.netloc == expected.netloc
            and url.username is None
            and url.password is None
        )

    async def submit(
        self,
        order: SubmitOrderRequest,
    ) -> SubmitOrderResponse:

        product_id = order.product_id or order.order_id

        order = order.model_copy(
            update={"product_id": product_id}
        )

        runnable = self.is_runnable(order)

        response = SubmitOrderResponse(
            accepted=True,
            product_id=product_id,
            message="Order accepted",
        )

        async with self.db.transaction() as conn:

            async with conn.execute(
                """
                SELECT response_json
                FROM orders
                WHERE order_id = ?
                """,
                (order.order_id,),
            ) as cursor:

                existing = await cursor.fetchone()

            if existing:
                return SubmitOrderResponse.model_validate_json(
                    existing["response_json"]
                )

            await conn.execute(
                """
                INSERT INTO orders (
                    order_id,
                    run_id,
                    product_id,
                    kind,
                    request_json,
                    response_json,
                    runnable,
                    state
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 'queued')
                """,
                (
                    order.order_id,
                    order.run_id,
                    product_id,
                    order.kind,
                    self.serialize_order(order),
                    response.model_dump_json(),
                    int(runnable),
                ),
            )

            await conn.execute(
                """
                INSERT OR IGNORE INTO products (
                    product_id,
                    client_name
                )
                VALUES (?, ?)
                """,
                (
                    product_id,
                    order.client_name,
                ),
            )

        if runnable:
            self.available.set()

        return response

    async def get_status(
        self,
        order_id: str,
    ) -> OrderStatusResponse:

        row = await self.db.fetchone(
            """
            SELECT state, stage, note, release
            FROM orders
            WHERE order_id = ?
            """,
            (order_id,),
        )

        if row is None:
            return OrderStatusResponse(
                state="failed",
                note="Unknown order",
            )

        return OrderStatusResponse.model_validate(row)

    async def update_status(
        self,
        order_id: str,
        status: OrderStatusResponse,
    ):

        count = await self.db.execute(
            """
            UPDATE orders
            SET state = ?,
                stage = ?,
                note = ?,
                release = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE order_id = ?
            """,
            (
                status.state,
                status.stage,
                status.note,
                status.release,
                order_id,
            ),
        )

        if count == 0:
            raise KeyError("Unknown order")

    async def get_order(
        self,
        order_id: str,
    ) -> SubmitOrderRequest | None:

        row = await self.db.fetchone(
            """
            SELECT request_json
            FROM orders
            WHERE order_id = ?
            """,
            (order_id,),
        )

        if row is None:
            return None

        return SubmitOrderRequest.model_validate_json(
            row["request_json"]
        )

    async def next_order(self) -> SubmitOrderRequest:

        while True:

            self.available.clear()

            async with self.db.transaction() as conn:

                async with conn.execute(
                    """
                    SELECT order_id, request_json
                    FROM orders
                    WHERE state = 'queued'
                      AND runnable = 1
                    ORDER BY created_at, rowid
                    LIMIT 1
                    """
                ) as cursor:

                    row = await cursor.fetchone()

                if row:
                    order = SubmitOrderRequest.model_validate_json(
                        row["request_json"]
                    )

                    await conn.execute(
                        """
                        UPDATE orders
                        SET state = 'discovering',
                            updated_at = CURRENT_TIMESTAMP
                        WHERE order_id = ?
                        """,
                        (row["order_id"],),
                    )

                    return order

            await self.available.wait()
