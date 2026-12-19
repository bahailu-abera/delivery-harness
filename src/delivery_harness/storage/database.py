import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite


SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    product_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    request_json TEXT NOT NULL,
    response_json TEXT NOT NULL,
    runnable INTEGER NOT NULL DEFAULT 1,
    state TEXT NOT NULL DEFAULT 'queued',
    stage TEXT,
    note TEXT,
    release TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS products (
    product_id TEXT PRIMARY KEY,
    client_name TEXT NOT NULL,
    repo_url TEXT,
    active_version TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS releases (
    product_id TEXT NOT NULL,
    version TEXT NOT NULL,
    order_id TEXT NOT NULL,
    commit_sha TEXT,
    artifact_id TEXT,
    instance_id TEXT,
    internal_url TEXT,
    status TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (product_id, version)
);

CREATE TABLE IF NOT EXISTS stage_runs (
    id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL,
    product_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    harness TEXT NOT NULL,
    model TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cost_usd REAL,
    duration_ms INTEGER,
    outcome TEXT NOT NULL,
    commit_sha TEXT,
    error TEXT,
    started_at TEXT DEFAULT CURRENT_TIMESTAMP,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS deliveries (
    product_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    state TEXT NOT NULL,
    response_json TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (product_id, request_id)
);

CREATE TABLE IF NOT EXISTS relay_messages (
    message_id TEXT PRIMARY KEY,
    response_json TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS discovery_answers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    question TEXT NOT NULL,
    answer_json TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS webhook_events (
    message_id TEXT PRIMARY KEY,
    product_id TEXT,
    event_type TEXT NOT NULL,
    state TEXT NOT NULL,
    response_json TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_orders_queue
ON orders(state, runnable, created_at);

CREATE INDEX IF NOT EXISTS idx_stage_runs_order
ON stage_runs(order_id);

CREATE INDEX IF NOT EXISTS idx_discovery_order
ON discovery_answers(order_id);
"""


class Database:

    def __init__(self, path: Path):
        self.path = Path(path)
        self.connection = None
        self.lock = asyncio.Lock()

    async def initialize(self):
        self.path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        os.chmod(self.path.parent, 0o700)

        fd = os.open(
            self.path,
            os.O_CREAT | os.O_RDWR,
            0o600,
        )
        os.close(fd)
        os.chmod(self.path, 0o600)

        self.connection = await aiosqlite.connect(
            self.path,
            isolation_level=None,
        )

        self.connection.row_factory = aiosqlite.Row

        await self.connection.execute(
            "PRAGMA journal_mode=WAL"
        )

        await self.connection.execute(
            "PRAGMA busy_timeout=5000"
        )

        await self.connection.executescript(SCHEMA)

        # Additive migration; retains all previously persisted orders.
        async with self.transaction() as conn:
            async with conn.execute("PRAGMA table_info(orders)") as cursor:
                columns = {row["name"] for row in await cursor.fetchall()}
            for name, declaration in (
                ("retry_count", "INTEGER NOT NULL DEFAULT 0"),
                ("next_retry_at", "INTEGER"),
            ):
                if name not in columns:
                    await conn.execute(f"ALTER TABLE orders ADD COLUMN {name} {declaration}")

    async def close(self):
        if self.connection is not None:
            await self.connection.close()
            self.connection = None

    @asynccontextmanager
    async def transaction(self):

        async with self.lock:

            await self.connection.execute(
                "BEGIN IMMEDIATE"
            )

            try:
                yield self.connection
                await self.connection.commit()

            except BaseException:
                await self.connection.rollback()
                raise

    async def execute(self, query, parameters=()):
        async with self.lock:
            async with self.connection.execute(
                query,
                parameters,
            ) as cursor:
                return cursor.rowcount

    async def fetchone(self, query, parameters=()):
        async with self.lock:
            async with self.connection.execute(
                query,
                parameters,
            ) as cursor:

                row = await cursor.fetchone()

                return dict(row) if row else None

    async def fetchall(self, query, parameters=()):
        async with self.lock:
            async with self.connection.execute(
                query,
                parameters,
            ) as cursor:

                rows = await cursor.fetchall()

                return [dict(row) for row in rows]
