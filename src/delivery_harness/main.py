import logging
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI

from delivery_harness.config import get_settings


settings = get_settings()

logging.basicConfig(
    level=settings.log_level.upper(),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.initialize_directories()

    logger.info("Starting %s", settings.harness_name)
    logger.info("Transport: %s", settings.simhours_transport)
    logger.info(
        "Deployment backend: %s",
        settings.deployment_backend or "not configured",
    )

    yield

    logger.info("Shutting down harness")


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
