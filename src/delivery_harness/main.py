import asyncio
import logging
from contextlib import asynccontextmanager, suppress

import uvicorn
from fastapi import FastAPI

from delivery_harness.config import get_settings
from delivery_harness.storage.database import Database
from delivery_harness.storage.ledger import ExecutionLedger

from delivery_harness.communication.factory_contract import (
    FactoryContract,
)
from delivery_harness.communication.relay import RelayClient
from delivery_harness.orchestration.order_manager import (
    OrderManager,
)
from delivery_harness.runtime.router import RuntimeRouter

from delivery_harness.agents.llm import LLMClient

from delivery_harness.orchestration.pipeline import (
    Pipeline,
)


settings = get_settings()

logging.basicConfig(
    level=settings.log_level.upper(),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)

logging.getLogger("httpx").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)


database = Database(settings.database_path)

ledger = ExecutionLedger(database)

orders = OrderManager(database)

router = RuntimeRouter()

contract = FactoryContract(
    settings=settings,
    orders=orders,
    router=router,
    database=database,
)


@asynccontextmanager
async def lifespan(app: FastAPI):

    settings.initialize_directories()

    await database.initialize()

    llm = LLMClient(settings)

    pipeline = Pipeline(
        settings=settings,
        orders=orders,
        ledger=ledger,
        llm=llm,
    )

    pipeline_task = asyncio.create_task(
        pipeline.run()
    )

    logger.info("Starting %s", settings.harness_name)

    logger.info(
        "Database initialized: %s",
        settings.database_path,
    )

    relay_task = None

    try:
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
                    "Relay key missing"
                )

        else:
            logger.warning(
                "HTTPS transport is not implemented"
            )

        yield

    finally:

        if relay_task:
            relay_task.cancel()

            with suppress(asyncio.CancelledError):
                await relay_task

        active_deliveries = list(
            contract.delivery_tasks.values()
        )

        if active_deliveries:
            for task in active_deliveries:
                task.cancel()

            await asyncio.gather(
                *active_deliveries,
                return_exceptions=True,
            )

        pipeline_task.cancel()

        with suppress(asyncio.CancelledError):
            await pipeline_task

        await llm.close()

        await database.close()

        logger.info("Harness stopped")


app = FastAPI(
    title=settings.harness_name,
    version=settings.harness_version,
    lifespan=lifespan,
)


@app.get("/health")
async def health():

    await database.fetchone(
        "SELECT 1 AS healthy"
    )

    return {
        "status": "healthy",
        "name": settings.harness_name,
        "version": settings.harness_version,
        "transport": settings.simhours_transport,
        "deployment_backend": settings.deployment_backend,
        "database": "connected",
    }


def main():
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=settings.port,
    )


if __name__ == "__main__":
    main()
