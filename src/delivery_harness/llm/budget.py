"""Durable paid-call spending reservations. All amounts are integer micro-USD."""
import json
import sqlite3
import uuid
from contextlib import closing
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from pathlib import Path
from datetime import datetime, timedelta, timezone


def usd_to_micro(value):
    amount = Decimal(str(value))
    if not amount.is_finite() or amount < 0:
        raise ValueError("Invalid USD budget")
    return int((amount * 1_000_000).to_integral_value(rounding=ROUND_FLOOR))


def token_charge(input_tokens, output_tokens, input_per_million, output_per_million):
    """USD/1M token * tokens = micro-USD (round upward)."""
    rates = [Decimal(str(x)) for x in (input_per_million, output_per_million)]
    if any(not x.is_finite() or x < 0 for x in rates):
        raise ValueError("Invalid token rate")
    if any(type(x) is not int or x < 0 for x in (input_tokens, output_tokens)):
        raise ValueError("Invalid token count")
    charge = input_tokens * rates[0] + output_tokens * rates[1]
    return int(charge.to_integral_value(rounding=ROUND_CEILING))


class BudgetLedger:
    def __init__(self, path, budget_usd, stage_limits_json):
        self.path = Path(path)
        self.limit = usd_to_micro(budget_usd)
        limits = json.loads(stage_limits_json)
        if not isinstance(limits, dict):
            raise ValueError("Stage limits must be a JSON object")
        self.stage_limits = {name: usd_to_micro(value) for name, value in limits.items()}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS llm_paid_usage (
                    id TEXT PRIMARY KEY,
                    run_id TEXT, order_id TEXT, stage TEXT NOT NULL,
                    task_id TEXT, model TEXT NOT NULL,
                    input_token_estimate INTEGER NOT NULL,
                    output_token_limit INTEGER NOT NULL,
                    reserved_micro_usd INTEGER NOT NULL,
                    charged_micro_usd INTEGER,
                    input_tokens INTEGER, output_tokens INTEGER,
                    state TEXT NOT NULL CHECK(state IN ('reserved','settled','uncertain')),
                    outcome TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS llm_paid_usage_stage ON llm_paid_usage(stage)")

    def connect(self):
        # Explicit transaction control; close connection via contextlib.closing
        # in methods (sqlite's context manager alone does not close it).
        return sqlite3.connect(self.path, timeout=10, isolation_level=None)

    @staticmethod
    def week_start(now=None):
        # 03:00 Monday EAT = 00:00 Monday UTC. Ethiopia has no DST.
        now = now or datetime.now(timezone.utc)
        utc = now.astimezone(timezone.utc)
        return (utc - timedelta(days=utc.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        ).strftime("%Y-%m-%d %H:%M:%S")

    def used(self, db, stage=None, cutoff=None):
        # Keep in-flight reservations from earlier weeks until resolved.
        # Also count any call settled during this week (cross-boundary calls).
        query = """SELECT COALESCE(SUM(COALESCE(charged_micro_usd,reserved_micro_usd)),0)
                   FROM llm_paid_usage
                   WHERE (created_at >= ? OR updated_at >= ? OR state='reserved')"""
        cutoff = cutoff or self.week_start()
        args = (cutoff, cutoff)
        if stage is not None:
            query += " AND stage=?"
            args += (stage,)
        return db.execute(query, args).fetchone()[0]

    def reserve(self, *, run_id, order_id, stage, task_id, model, input_estimate,
                output_limit, amount):
        """Return opaque call ID or None. BEGIN IMMEDIATE serializes reservations."""
        if type(amount) is not int or amount < 0:
            raise ValueError("Invalid reservation")
        db = self.connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            cutoff = self.week_start()
            if self.used(db, cutoff=cutoff) + amount > self.limit or (
                stage in self.stage_limits
                and self.used(db, stage, cutoff=cutoff) + amount > self.stage_limits[stage]
            ):
                db.rollback()
                return None
            call_id = uuid.uuid4().hex
            db.execute("""
                INSERT INTO llm_paid_usage
                (id,run_id,order_id,stage,task_id,model,input_token_estimate,
                 output_token_limit,reserved_micro_usd,state)
                VALUES (?,?,?,?,?,?,?,?,?,'reserved')
            """, (call_id,run_id,order_id,stage,task_id,model,input_estimate,output_limit,amount))
            db.commit()
            return call_id
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def settle(self, call_id, charged, input_tokens, output_tokens):
        # Record even unexpected overage; next reservation will fail if over limit.
        # Do not clamp actual usage to the reservation.
        if type(charged) is not int or charged < 0:
            raise ValueError("Invalid charge")
        db = self.connect()
        try:
            db.execute("""
                UPDATE llm_paid_usage SET charged_micro_usd=?, input_tokens=?,
                    output_tokens=?, state='settled', outcome='response',
                    updated_at=CURRENT_TIMESTAMP
                WHERE id=? AND state='reserved'
            """, (charged,input_tokens,output_tokens,call_id))
        finally:
            db.close()

    def uncertain(self, call_id, outcome):
        # Timeouts, missing usage, crashes, and ambiguous provider failures
        # retain the reservation. Never assume a failed call was unbilled.
        db = self.connect()
        try:
            db.execute("""
                UPDATE llm_paid_usage SET state='uncertain', outcome=?,
                    updated_at=CURRENT_TIMESTAMP
                WHERE id=? AND state='reserved'
            """, (outcome,call_id))
        finally:
            db.close()

    def summary(self):
        db = self.connect()
        try:
            cutoff = self.week_start()
            used = self.used(db, cutoff=cutoff)
            return {"week_start_utc": cutoff, "limit_micro_usd": self.limit,
                    "used_micro_usd": used, "remaining_micro_usd": max(0, self.limit-used)}
        finally:
            db.close()
