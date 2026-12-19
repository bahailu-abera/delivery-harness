import asyncio
import hashlib
import json
import logging
import random
from datetime import datetime, timezone
from urllib.parse import urlsplit

from delivery_harness.config import get_settings
from delivery_harness.storage.database import Database
from delivery_harness.models.contract import (
    SubmitOrderRequest,
    SubmitOrderResponse,
    OrderStatusResponse,
)


logger = logging.getLogger(__name__)


class OrderManager:

    def __init__(self, database: Database):
        self.db = database
        self.available = asyncio.Event()

    @staticmethod
    def scoped_id(prefix: str, run_id: str, order_id: str) -> str:
        identity = json.dumps(
            [run_id, order_id], ensure_ascii=False, separators=(",", ":")
        )
        return f"{prefix}-{hashlib.sha256(identity.encode()).hexdigest()}"

    @staticmethod
    def hydrate(row) -> SubmitOrderRequest:
        order = SubmitOrderRequest.model_validate_json(row["request_json"])
        order.bind_storage_id(row["order_id"])
        return order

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

        storage_id = self.scoped_id("ord", order.run_id, order.order_id)

        # New products receive unique IDs by default. Change orders use
        # the previously returned product ID.
        product_id = order.product_id or self.scoped_id(
            "product", order.run_id, order.order_id
        )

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
                WHERE run_id = ?
                  AND json_extract(request_json, '$.order_id') = ?
                """,
                (order.run_id, order.order_id),
            ) as cursor:

                existing = await cursor.fetchone()

            if existing:
                return SubmitOrderResponse.model_validate_json(
                    existing["response_json"]
                )

            # Do not allow a live order to claim a product from a
            # different run. Contract-check fixtures are not runnable.
            if runnable:
                async with conn.execute(
                    "SELECT run_id FROM orders WHERE product_id = ? LIMIT 1",
                    (product_id,),
                ) as cursor:
                    owner = await cursor.fetchone()

                if order.kind == "change":
                    if owner is None or owner["run_id"] != order.run_id:
                        raise ValueError("Change product does not belong to this run")
                elif owner is not None:
                    raise ValueError("New product ID already belongs to an order")

                if order.kind == "new_product":
                    async with conn.execute(
                        "SELECT 1 FROM products WHERE product_id = ?",
                        (product_id,),
                    ) as cursor:
                        reserved = await cursor.fetchone()
                    if reserved:
                        raise ValueError("New product ID already exists")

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
                    storage_id,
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

        logger.info(
            "Order persisted: run=%s order=%s product=%s runnable=%s",
            order.run_id, order.order_id, product_id, runnable,
        )

        if runnable:
            self.available.set()

        return response

    async def find_order(self, order_id: str, run_id: str | None = None):
        # Both legacy and scoped rows keep the original ID in request_json.
        # Without a run context, refuse to guess between ambiguous IDs.
        query = """
            SELECT *
            FROM orders
            WHERE (order_id = ? OR json_extract(request_json, '$.order_id') = ?)
        """
        parameters = (order_id, order_id)
        if run_id is not None:
            query += " AND run_id = ?"
            parameters += (run_id,)
        rows = await self.db.fetchall(query + " LIMIT 2", parameters)
        if len(rows) > 1:
            raise ValueError("Ambiguous order ID: run context is required")
        return rows[0] if rows else None

    async def get_status(
        self,
        order_id: str,
        run_id: str | None = None,
    ) -> OrderStatusResponse:

        row = await self.find_order(order_id, run_id)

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
        run_id: str | None = None,
    ) -> SubmitOrderRequest | None:

        row = await self.find_order(order_id, run_id)
        return self.hydrate(row) if row else None

    # Only a single pipeline worker may own this database. Deployment and
    # release operations are excluded from automatic replay.
    SAFE_RETRY_STAGES = {"discovery", "mold", "repository", "planning", "implementation", "examining", "repair", "verification"}

    # These stages reuse the completed discovery checkpoint and do not
    # require the Sim Hours world to be reachable for their own work.
    OFFLINE_RETRY_STAGES = SAFE_RETRY_STAGES - {"discovery"}

    def retry_credentials_ok(self, order, stage, delay):
        if stage in self.OFFLINE_RETRY_STAGES:
            return True
        return self.valid_until(order, delay)

    @staticmethod
    def valid_until(order, delay):
        try:
            expires = datetime.fromisoformat(order.world.expires_at.replace("Z", "+00:00"))
            if expires.tzinfo is None:
                return False
            return expires.timestamp() > datetime.now(timezone.utc).timestamp() + delay
        except (AttributeError, ValueError, TypeError, OverflowError):
            return False

    async def schedule_retry(self, order, reason: str, immediate=False) -> bool:
        async with self.db.transaction() as conn:
            async with conn.execute(
                "SELECT state, stage, retry_count FROM orders WHERE order_id = ?",
                (order.storage_order_id,),
            ) as cursor:
                row = await cursor.fetchone()
            if not row or row["state"] not in {"discovering", "building", "testing"}:
                return False
            if row["stage"] not in self.SAFE_RETRY_STAGES or row["retry_count"] >= get_settings().llm_order_retry_limit:
                logger.warning("Retry declined: order=%s stage=%s retries=%s", order.order_id, row["stage"], row["retry_count"])
                return False
            async with conn.execute(
                "SELECT 1 FROM releases WHERE order_id = ? AND status IN ('verified','live')",
                (order.storage_order_id,),
            ) as cursor:
                if await cursor.fetchone():
                    return False
            delay = 2 if immediate else min(
                600, 60 * (2 ** min(row["retry_count"], 5)) + random.randint(0, 10)
            )
            if not self.retry_credentials_ok(order, row["stage"], delay):
                logger.warning("Retry declined: order=%s stage=%s world credentials expired or expire before delay", order.order_id, row["stage"])
                return False
            if not self.valid_until(order, delay):
                logger.warning("World expiration elapsed or unknown; allowing local-stage retry: order=%s stage=%s", order.order_id, row["stage"])
            await conn.execute(
                """
                UPDATE orders SET state='queued', retry_count=retry_count+1,
                    next_retry_at=CAST(strftime('%s','now') AS INTEGER)+?,
                    note=?, updated_at=CURRENT_TIMESTAMP
                WHERE order_id=?
                """,
                (delay, f"Retry scheduled: {reason}", order.storage_order_id),
            )
        self.available.set()
        logger.warning("Order retry scheduled: order=%s delay=%ds reason=%s", order.order_id, delay, reason)
        return True

    async def recover_interrupted(self):
        # Startup recovery for the previous *single* worker process.
        rows = await self.db.fetchall(
            """SELECT order_id, request_json FROM orders
               WHERE runnable=1 AND state IN ('discovering','building','testing','deploying')"""
        )
        for row in rows:
            order = self.hydrate(row)
            if not await self.schedule_retry(order, "worker interrupted", immediate=True):
                await self.update_status(order.storage_order_id, OrderStatusResponse(
                    state="failed", note="Interrupted order requires reconciliation or manual retry"
                ))

    async def next_order(self) -> SubmitOrderRequest:

        while True:

            self.available.clear()

            async with self.db.transaction() as conn:

                async with conn.execute(
                    """
                    SELECT order_id, request_json, retry_count, stage
                    FROM orders
                    WHERE state = 'queued'
                      AND runnable = 1
                      AND (next_retry_at IS NULL OR next_retry_at <= CAST(strftime('%s','now') AS INTEGER))
                    ORDER BY created_at, rowid
                    LIMIT 1
                    """
                ) as cursor:

                    row = await cursor.fetchone()

                if row:
                    order = self.hydrate(row)
                    if row["retry_count"] and not self.retry_credentials_ok(order, row["stage"], 0):
                        await conn.execute(
                            "UPDATE orders SET state='failed', next_retry_at=NULL, "
                            "note='Automatic retry credentials expired or unparseable', "
                            "updated_at=CURRENT_TIMESTAMP WHERE order_id=?",
                            (row["order_id"],),
                        )
                        continue

                    await conn.execute(
                        """
                        UPDATE orders
                        SET state = 'discovering',
                            stage = 'discovery',
                            next_retry_at = NULL,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE order_id = ?
                        """,
                        (row["order_id"],),
                    )

                    return order

            try:
                await asyncio.wait_for(self.available.wait(), timeout=2)
            except TimeoutError:
                pass
