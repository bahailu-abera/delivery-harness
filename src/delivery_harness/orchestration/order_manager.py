import asyncio

from delivery_harness.models.contract import (
    SubmitOrderRequest,
    SubmitOrderResponse,
    OrderStatusResponse,
)


class OrderManager:

    def __init__(self):
        self.orders = {}
        self.statuses = {}
        self.responses = {}

        self.queue = asyncio.Queue()
        self.lock = asyncio.Lock()

    async def submit(
        self,
        order: SubmitOrderRequest,
    ) -> SubmitOrderResponse:

        async with self.lock:

            if order.order_id in self.responses:
                return self.responses[order.order_id]

            product_id = (
                order.product_id or order.order_id
            )

            order = order.model_copy(
                update={"product_id": product_id}
            )

            response = SubmitOrderResponse(
                accepted=True,
                product_id=product_id,
                message="Order accepted",
            )

            self.orders[order.order_id] = order

            self.statuses[order.order_id] = (
                OrderStatusResponse(state="queued")
            )

            self.responses[order.order_id] = response

            await self.queue.put(order)

            return response

    async def get_status(
        self,
        order_id: str,
    ) -> OrderStatusResponse:

        async with self.lock:
            return self.statuses.get(
                order_id,
                OrderStatusResponse(
                    state="failed",
                    note="Unknown order",
                ),
            )

    async def update_status(
        self,
        order_id: str,
        status: OrderStatusResponse,
    ):
        async with self.lock:
            if order_id not in self.orders:
                raise KeyError("Unknown order")

            self.statuses[order_id] = status

    async def next_order(self):
        return await self.queue.get()
