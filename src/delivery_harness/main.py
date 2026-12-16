import asyncio
import logging

from contextlib import (
    asynccontextmanager,
    suppress,
)

from fastapi import FastAPI

import uvicorn

from delivery_harness.config import (
    get_settings,
)

from delivery_harness.storage.database import (
    Database,
)

from delivery_harness.storage.ledger import (
    ExecutionLedger,
)

from delivery_harness.orchestration.order_manager import (
    OrderManager,
)

from delivery_harness.orchestration.pipeline import (
    Pipeline,
)

from delivery_harness.communication.factory_contract import (
    FactoryContract,
)

from delivery_harness.communication.relay import (
    RelayClient,
)

from delivery_harness.runtime.router import (
    RuntimeRouter,
)

from delivery_harness.agents.llm import (
    LLMClient,
)


settings = get_settings()

logging.basicConfig(
    level=settings.log_level.upper(),
)

logging.getLogger("httpx").setLevel(
    logging.WARNING
)

logger = logging.getLogger(__name__)

database = Database(
    settings.database_path
)

ledger = ExecutionLedger(database)

orders = OrderManager(database)

router = RuntimeRouter(
    database=database,
    timeout=getattr(
        settings,
        "app_request_timeout",
        45,
    ),
)

contract = FactoryContract(
    settings=settings,
    orders=orders,
    router=router,
    database=database,
)


@asynccontextmanager
async def lifespan(app: FastAPI):

    relay_task = None
    pipeline_task = None

    pipeline = None
    llm = None

    settings.initialize_directories()

    await database.initialize()

    logger.info(
        "Database initialized: %s",
        settings.database_path,
    )

    try:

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

        if (
            settings.simhours_transport == "relay"
            and settings.simhours_relay_key
        ):

            relay = RelayClient(
                settings=settings,
                contract=contract,
            )

            relay_task = asyncio.create_task(
                relay.run()
            )

        else:

            logger.warning(
                "Relay transport not configured"
            )

        yield

    finally:

        if relay_task:

            relay_task.cancel()

            with suppress(asyncio.CancelledError):
                await relay_task

        if pipeline_task:

            pipeline_task.cancel()

            with suppress(asyncio.CancelledError):
                await pipeline_task

        delivery_tasks = list(
            getattr(
                contract,
                "delivery_tasks",
                {},
            ).values()
        )

        for task in delivery_tasks:
            task.cancel()

        if delivery_tasks:

            await asyncio.gather(
                *delivery_tasks,
                return_exceptions=True,
            )

        if pipeline:
            await pipeline.close()

        await router.close()

        if llm:
            await llm.close()

        await database.close()


app = FastAPI(
    title=settings.harness_name,
    version=settings.harness_version,
    lifespan=lifespan,
)


@app.get("/health")
async def health():

    await database.fetchone("SELECT 1")

    return {
        "status": "healthy",
        "name": settings.harness_name,
        "version": settings.harness_version,
        "transport": settings.simhours_transport,
        "deployment_backend": "process",
        "database": "connected",
    }


if __name__ == "__main__":

    uvicorn.run(
        app,
        host="0.0.0.0",
        port=settings.port,
    )
