"""Operator-only, local maintenance. Stop harness before invoking."""
import argparse
import json
import sqlite3
from datetime import datetime, timezone

parser = argparse.ArgumentParser()
parser.add_argument("run_id")
parser.add_argument("--db", default="/data/state/harness.db")
args = parser.parse_args()

with sqlite3.connect(args.db, timeout=15) as conn:
    conn.row_factory = sqlite3.Row
    conn.execute("BEGIN IMMEDIATE")
    rows = conn.execute("""SELECT order_id,state,stage,request_json
                          FROM orders WHERE run_id=? AND runnable=1""",
                        (args.run_id,)).fetchall()
    if not rows:
        raise SystemExit("No runnable order found for this exact run ID")
    for row in rows:
        expiry = datetime.fromisoformat(
            json.loads(row["request_json"])["world"]["expires_at"].replace("Z", "+00:00")
        )
        if expiry.tzinfo is None or expiry > datetime.now(timezone.utc):
            raise SystemExit("Credentials not confirmed expired; no changes")
        if row["state"] not in {"queued", "discovering", "building", "testing", "failed"}:
            raise SystemExit(f"Unsafe state {row['state']}; reconcile manually; no changes")
        if conn.execute("""SELECT 1 FROM releases WHERE order_id=?
                            AND status IN ('verified','live','draining')""",
                        (row["order_id"],)).fetchone():
            raise SystemExit("Published or verified release exists; no changes")
    for row in rows:
        conn.execute("""UPDATE orders SET state='failed', next_retry_at=NULL,
                         note='Operator parked expired run; checkpoints retained',
                         updated_at=CURRENT_TIMESTAMP WHERE order_id=?""",
                     (row["order_id"],))
    print(f"Parked {len(rows)} expired order(s); checkpoints and paid budget unchanged.")
