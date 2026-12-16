import asyncio
import logging
from contextlib import asynccontextmanager, suppress

import uvicorn
from fastapi import FastAPI

from delivery_harness.config import get_settings
from delivery_harness.communication.factory_contract import (
    FactoryContract,
)
from delivery_harness.communication.relay import RelayClient
from delivery_harness.orchestration.order_manager import (
    OrderManager,
)
from delivery_harness.runtime.router import RuntimeRouter


settings = get_settings()

logging.basicConfig(
    level=settings.log_level.upper(),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)

logger = logging.getLogger(__name__)

orders = OrderManager()
router = RuntimeRouter()

contract = FactoryContract(
    settings=settings,
    orders=orders,
    router=router,
)


@asynccontextmanager
async def lifespan(app: FastAPI):

    settings.initialize_directories()

    logger.info(
        "Starting %s",
        settings.harness_name,
    )

    relay_task = None

    if settings.simhours_transport == "relay":

        if settings.simhours_relay_key:

            relay = RelayClient(
                settings=settings,
                contract=contract,
            )

            relay_task = asyncio.create_task(
                relay.run()
            )

        else:
            logger.warning(
                "Relay key missing; running locally only"
            )

    else:
        logger.warning(
            "HTTPS transport is not implemented yet"
        )

    try:
        yield

    finally:
        if relay_task:
            relay_task.cancel()

            with suppress(asyncio.CancelledError):
                await relay_task

        logger.info("Harness stopped")


app = FastAPI(
    title=settings.harness_name,
    version=settings.harness_version,
    lifespan=lifespan,
)


@app.get("/health")
async def health():
    return {
        "status": "healthy",
        "name": settings.harness_name,
        "version": settings.harness_version,
        "transport": settings.simhours_transport,
        "deployment_backend": settings.deployment_backend,
    }


def main():
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=settings.port,
    )


if __name__ == "__main__":
    main()
