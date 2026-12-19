import asyncio
from typing import Any

from delivery_harness.config import Settings
from delivery_harness.models.contract import (
    DescribeResponse,
    SubmitOrderRequest,
    OrderStatusRequest,
    DeliverRequest,
)
from delivery_harness.orchestration.order_manager import (
    OrderManager,
)
from delivery_harness.runtime.router import RuntimeRouter

from delivery_harness.storage.database import Database

from delivery_harness.models.contract import DeliverResponse


class FactoryContract:

    def __init__(
        self,
        settings: Settings,
        orders: OrderManager,
        router: RuntimeRouter,
        database: Database,
    ):
        self.settings = settings
        self.orders = orders
        self.router = router
        self.db = database

        self.delivery_tasks = {}
        self.delivery_lock = asyncio.Lock()

    async def describe(self):
        return DescribeResponse(
            name=self.settings.harness_name,
            version=self.settings.harness_version,
        )

    async def submit_order(self, arguments, run_id=None):
        request = SubmitOrderRequest.model_validate(
            arguments
        )

        if run_id and run_id != request.run_id and self.orders.is_runnable(request):
            raise ValueError("Order run ID does not match Relay run ID")

        return await self.orders.submit(request)

    async def order_status(self, arguments, run_id=None):
        request = OrderStatusRequest.model_validate(
            arguments
        )

        return await self.orders.get_status(
            request.order_id, run_id=run_id
        )

    async def _execute_delivery(
        self,
        request: DeliverRequest,
    ) -> DeliverResponse:

        key = (
            request.product_id,
            request.request_id,
        )

        try:
            response = await self.router.deliver(request)

            await self.db.execute(
                """
                UPDATE deliveries
                SET state = 'completed',
                    response_json = ?
                WHERE product_id = ?
                AND request_id = ?
                """,
                (
                    response.model_dump_json(),
                    *key,
                ),
            )

            return response

        finally:
            async with self.delivery_lock:
                self.delivery_tasks.pop(key, None)


    async def deliver(self, arguments):

        request = DeliverRequest.model_validate(arguments)

        key = (
            request.product_id,
            request.request_id,
        )

        async with self.delivery_lock:

            task = self.delivery_tasks.get(key)

            if task is None:

                existing = await self.db.fetchone(
                    """
                    SELECT state, response_json
                    FROM deliveries
                    WHERE product_id = ?
                    AND request_id = ?
                    """,
                    key,
                )

                if existing:

                    if existing["state"] == "completed":

                        return DeliverResponse.model_validate_json(
                            existing["response_json"]
                        )

                    raise RuntimeError(
                        "Previous delivery requires reconciliation"
                    )

                await self.db.execute(
                    """
                    INSERT INTO deliveries (
                        product_id,
                        request_id,
                        state
                    )
                    VALUES (?, ?, 'processing')
                    """,
                    key,
                )

                task = asyncio.create_task(
                    self._execute_delivery(request)
                )

                self.delivery_tasks[key] = task

        return await asyncio.shield(task)

    async def dispatch(
        self,
        name: str,
        arguments: dict[str, Any],
        run_id: str | None = None,
    ) -> dict:

        match name:
            case "describe":
                result = await self.describe()

            case "submit_order":
                result = await self.submit_order(
                    arguments, run_id=run_id
                )

            case "order_status":
                result = await self.order_status(
                    arguments, run_id=run_id
                )

            case "deliver":
                result = await self.deliver(arguments)

            case _:
                raise ValueError("Unknown Factory tool")

        return result.model_dump(
            mode="json",
            exclude_none=True,
        )
