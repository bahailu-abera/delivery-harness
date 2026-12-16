from delivery_harness.models.contract import (
    DeliverRequest,
    DeliverResponse,
    WebhookEvent,
)


class RuntimeRouter:

    async def deliver(
        self,
        request: DeliverRequest,
    ) -> DeliverResponse:

        return DeliverResponse(
            request_id=request.request_id,
            status="rejected",
            summary="Product runtime is not available",
        )

    async def webhook(
        self,
        event: WebhookEvent,
        message_id: str,
        product_id: str | None = None,
        run_id: str | None = None,
    ) -> dict:

        raise RuntimeError(
            "Product webhook runtime is not available"
        )
