import time
import uuid
from dataclasses import dataclass
from contextlib import asynccontextmanager

from delivery_harness.storage.database import Database


@dataclass
class StageRun:
    id: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    commit_sha: str | None = None
    outcome: str = "success"
    error: str | None = None


class ExecutionLedger:

    def __init__(self, database: Database):
        self.db = database

    @asynccontextmanager
    async def record(
        self,
        order_id: str,
        product_id: str,
        stage: str,
        harness: str,
        model: str | None = None,
    ):

        run = StageRun(id=str(uuid.uuid4()))

        started = time.monotonic()

        await self.db.execute(
            """
            INSERT INTO stage_runs (
                id,
                order_id,
                product_id,
                stage,
                harness,
                model,
                outcome
            )
            VALUES (?, ?, ?, ?, ?, ?, 'running')
            """,
            (
                run.id,
                order_id,
                product_id,
                stage,
                harness,
                model,
            ),
        )

        try:
            yield run

        except BaseException as exc:
            run.outcome = "failed"
            run.error = type(exc).__name__
            raise

        finally:
            duration_ms = int(
                (time.monotonic() - started) * 1000
            )

            await self.db.execute(
                """
                UPDATE stage_runs
                SET input_tokens = ?,
                    output_tokens = ?,
                    cost_usd = ?,
                    duration_ms = ?,
                    outcome = ?,
                    commit_sha = ?,
                    error = ?,
                    finished_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    run.input_tokens,
                    run.output_tokens,
                    run.cost_usd,
                    duration_ms,
                    run.outcome,
                    run.commit_sha,
                    run.error,
                    run.id,
                ),
            )

    async def get_order_runs(self, order_id: str):

        return await self.db.fetchall(
            """
            SELECT *
            FROM stage_runs
            WHERE order_id = ?
            ORDER BY started_at, rowid
            """,
            (order_id,),
        )
