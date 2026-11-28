#!/usr/bin/env python3
"""互斥压测：race_void_under_official。

反复把「官方期费率作废互斥」两路（结算升正 / 费率作废）同时起跑，断言：
- 每轮单胜，败方 409 整笔拒写；
- 败方零正式改：升正败则批次不 official，作废败则费率快照/台账不被 void；
- 互斥锁每轮释放干净，不留残锁。

用法：
    python scripts/race_void_under_official.py --rounds 50
"""
from __future__ import annotations

import argparse
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import db as dbmod  # noqa: E402
import funding_svc  # noqa: E402
import settle_svc  # noqa: E402
from db import connect  # noqa: E402
from locks import VOID_MUTEX_KEY  # noqa: E402

ADMIN = {"username": "admin", "role": "admin", "token": "race"}


def _setup(db_path: Path) -> None:
    dbmod.DB_PATH = db_path
    dbmod.init_db()
    with connect() as conn:
        conn.execute("UPDATE settle_batches SET official=0, status='void' WHERE official=1")
        conn.execute("UPDATE settle_batches SET status='locked', official=0 WHERE code='SET-0002'")
        conn.execute("UPDATE funding_snapshots SET status='accrued' WHERE code='FND-BTC-01'")
        conn.execute("UPDATE funding_ledgers SET status='accrued' WHERE snapshot_id=1")
        conn.execute("DELETE FROM settle_items WHERE batch_id=2")
        for row in conn.execute("SELECT * FROM positions").fetchall():
            fund = conn.execute(
                "SELECT COALESCE(SUM(payment),0) s FROM funding_ledgers"
                " WHERE sleeve_id=? AND instrument_id=? AND status='accrued'",
                (row["sleeve_id"], row["instrument_id"]),
            ).fetchone()["s"]
            conn.execute(
                "INSERT INTO settle_items(batch_id,sleeve_id,instrument_id,funding_payment,mtm_pnl,note)"
                " VALUES(2,?,?,?,0,'')",
                (row["sleeve_id"], row["instrument_id"], fund),
            )
        conn.commit()


def _run_once(fn, arg, out, key, barrier):
    barrier.wait(timeout=10)
    try:
        fn(arg, user=ADMIN)
        out[key] = "ok"
    except Exception as exc:  # noqa: BLE001
        code = getattr(exc, "status_code", None)
        out[key] = f"http:{code}" if code else f"err:{exc!r}"


def one_round() -> None:
    out: dict = {}
    barrier = threading.Barrier(2)
    ts = [
        threading.Thread(target=_run_once, args=(settle_svc.promote_batch, 2, out, "promote", barrier)),
        threading.Thread(target=_run_once, args=(funding_svc.void_snapshot, 1, out, "void", barrier)),
    ]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=20)

    assert set(out) == {"promote", "void"}, f"两路未跑完: {out}"
    wins = [k for k, v in out.items() if v == "ok"]
    assert len(wins) == 1, f"双成！{out}"
    loser = "promote" if wins[0] == "void" else "void"
    assert out[loser] == "http:409", f"败方须 409 整笔拒写，实际 {out[loser]}"

    with connect() as conn:
        batch = conn.execute("SELECT * FROM settle_batches WHERE id=2").fetchone()
        snap = conn.execute("SELECT * FROM funding_snapshots WHERE id=1").fetchone()
        ledgers = [r["status"] for r in conn.execute("SELECT status FROM funding_ledgers WHERE snapshot_id=1")]
        leftover = conn.execute("SELECT COUNT(*) c FROM write_locks WHERE resource=?", (VOID_MUTEX_KEY,)).fetchone()["c"]
    assert leftover == 0, "互斥锁未释放"
    if wins[0] == "promote":
        assert batch["official"] == 1 and batch["status"] == "official"
        assert snap["status"] == "settled", f"升正须锁内双写快照 settled，实际 {snap['status']}"
        assert all(s == "settled" for s in ledgers), f"升正须锁内双写台账 settled，实际 {ledgers}"
    else:
        assert snap["status"] == "void"
        assert batch["official"] == 0 and batch["status"] != "official", "败方(promote)零正式改"


def main() -> int:
    ap = argparse.ArgumentParser(description="race_void_under_official 互斥压测")
    ap.add_argument("--rounds", type=int, default=20)
    args = ap.parse_args()
    for i in range(1, args.rounds + 1):
        with tempfile.TemporaryDirectory() as tmp:
            _setup(Path(tmp) / "race.db")
            one_round()
        print(f"round {i}/{args.rounds} ok")
    print(f"race_void_under_official PASS rounds={args.rounds}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
