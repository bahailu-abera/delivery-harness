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


class FactoryContract:

    def __init__(
        self,
        settings: Settings,
        orders: OrderManager,
        router: RuntimeRouter,
    ):
        self.settings = settings
        self.orders = orders
        self.router = router

        self.delivery_results = {}
        self.delivery_tasks = {}
        self.delivery_lock = asyncio.Lock()

    async def describe(self):
        return DescribeResponse(
            name=self.settings.harness_name,
            version=self.settings.harness_version,
        )

    async def submit_order(self, arguments):
        request = SubmitOrderRequest.model_validate(
            arguments
        )

        return await self.orders.submit(request)

    async def order_status(self, arguments):
        request = OrderStatusRequest.model_validate(
            arguments
        )

        return await self.orders.get_status(
            request.order_id
        )

    async def deliver(self, arguments):
        request = DeliverRequest.model_validate(
            arguments
        )

        key = (
            request.product_id,
            request.request_id,
        )

        async with self.delivery_lock:

            if key in self.delivery_results:
                return self.delivery_results[key]

            task = self.delivery_tasks.get(key)

            if task is None:
                task = asyncio.create_task(
                    self.router.deliver(request)
                )

                self.delivery_tasks[key] = task

        try:
            response = await asyncio.shield(task)

        except Exception:
            async with self.delivery_lock:
                self.delivery_tasks.pop(key, None)

            raise

        async with self.delivery_lock:
            self.delivery_results[key] = response
            self.delivery_tasks.pop(key, None)

        return response

    async def dispatch(
        self,
        name: str,
        arguments: dict[str, Any],
    ) -> dict:

        match name:
            case "describe":
                result = await self.describe()

            case "submit_order":
                result = await self.submit_order(
                    arguments
                )

            case "order_status":
                result = await self.order_status(
                    arguments
                )

            case "deliver":
                result = await self.deliver(arguments)

            case _:
                raise ValueError("Unknown Factory tool")

        return result.model_dump(
            mode="json",
            exclude_none=True,
        )
