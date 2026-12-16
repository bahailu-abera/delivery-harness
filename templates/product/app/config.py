import os
from pathlib import Path


WORLD_MCP_URL = os.environ["WORLD_MCP_URL"]

WORLD_TOKEN = os.environ["WORLD_TOKEN"]

PRODUCT_ID = os.environ["PRODUCT_ID"]

PRODUCT_VERSION = os.environ["PRODUCT_VERSION"]

DATA_DIR = Path(
    os.environ.get("APP_DATA_DIR", "/app-data")
)

DATA_DIR.mkdir(
    parents=True,
    exist_ok=True,
)

DATABASE_PATH = DATA_DIR / "product.db"

PORT = int(
    os.environ.get("PORT", "8000")
)
