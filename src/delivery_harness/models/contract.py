from typing import Any, Literal

from pydantic import BaseModel, Field, PrivateAttr, SecretStr, model_validator


OrderKind = Literal["new_product", "change"]

OrderState = Literal[
    "queued",
    "discovering",
    "building",
    "testing",
    "deploying",
    "live",
    "failed",
]

DeliveryStatus = Literal[
    "handled",
    "deferred",
    "rejected",
]


class WorldConfig(BaseModel):
    mcp_url: str
    factory_token: SecretStr
    app_token: SecretStr
    expires_at: str

    # Optional webhook configuration
    webhook_secret: SecretStr | None = None
    inbound_url: str | None = None
    inbound_secret: SecretStr | None = None

class DescribeResponse(BaseModel):
    contract_version: Literal["1"] = "1"
    name: str
    version: str
    repo_url: str | None = None
    harnesses: list[str] | None = None
    models: list[str] | None = None


class SubmitOrderRequest(BaseModel):
    order_id: str
    run_id: str
    kind: OrderKind
    client_name: str
    request_text: str
    world: WorldConfig
    virtual_now: str

    product_id: str | None = None
    model_gateway: dict[str, Any] | None = None

    # Worker-only identity; never accepted from or serialized to Sim Hours.
    _storage_order_id: str | None = PrivateAttr(default=None)

    @property
    def storage_order_id(self) -> str:
        return self._storage_order_id or self.order_id

    def bind_storage_id(self, value: str) -> None:
        self._storage_order_id = value

    @model_validator(mode="after")
    def validate_change(self):
        if self.kind == "change" and not self.product_id:
            raise ValueError(
                "product_id is required for change orders"
            )

        return self


class SubmitOrderResponse(BaseModel):
    accepted: bool
    product_id: str | None = None
    message: str | None = None


class OrderStatusRequest(BaseModel):
    order_id: str


class OrderStatusResponse(BaseModel):
    state: OrderState
    stage: str | None = None
    note: str | None = None
    release: str | None = None


class DeliverRequest(BaseModel):
    product_id: str
    request_id: str
    kind: str
    virtual_now: str
    payload: dict[str, Any]


class DeliverResponse(BaseModel):
    request_id: str
    status: DeliveryStatus
    served_by_version: str | None = None
    summary: str | None = Field(
        default=None,
        max_length=2000,
    )


class ReleaseRecord(BaseModel):
    version: str
    product_id: str
    repo_url: str | None = None
    commit_sha: str | None = None
    image_digest: str | None = None
    webhook_url: str | None = None
    endpoints: dict[str, str] | None = None
    notes: str | None = None


class WebhookEvent(BaseModel):
    type: str
    timestamp: str
    data: dict[str, Any]
