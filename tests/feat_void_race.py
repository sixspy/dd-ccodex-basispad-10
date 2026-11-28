"""basispad-10 · 撮合癸边复现链：锁键「官方期费率作废互斥」两路互撞。

争用失败测：官方升正路径（结算封批）与费率作废路径（资金费率）同时抢
「官方期费率作废互斥」，无锁时两路双成——批次升正为 official 且已计提快照被
void，结算条目与费率台账分叉。收口后必须单胜，败方零正式改。
"""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("BASISPAD_TEST", "1")

import db as dbmod  # noqa: E402
import funding_svc  # noqa: E402
import settle_svc  # noqa: E402
from db import connect  # noqa: E402

MUTEX_KEY = "官方期费率作废互斥"
ADMIN = {"username": "admin", "role": "admin", "token": "race"}


@pytest.fixture
def racedb(tmp_path):
    prev = dbmod.DB_PATH
    dbmod.DB_PATH = tmp_path / "feat_void_race.db"
    try:
        dbmod.init_db()
        with connect() as conn:
            # 起笔：官方结算不在册，但有锁定批次待升正，且存在已计提费率
            conn.execute("UPDATE settle_batches SET official=0, status='void' WHERE official=1")
            conn.execute("UPDATE settle_batches SET status='locked', official=0 WHERE code='SET-0002'")
            conn.execute("UPDATE funding_snapshots SET status='accrued' WHERE code='FND-BTC-01'")
            conn.execute("UPDATE funding_ledgers SET status='accrued' WHERE snapshot_id=1")
            # 重算正式条目，令账实先对齐：竞态胜负只能由互斥锁决定，不得靠脏数据挡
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
        yield
    finally:
        dbmod.DB_PATH = prev


def _state():
    with connect() as conn:
        batch = conn.execute("SELECT * FROM settle_batches WHERE id=2").fetchone()
        snap = conn.execute("SELECT * FROM funding_snapshots WHERE id=1").fetchone()
        ledger_states = [r["status"] for r in conn.execute("SELECT * FROM funding_ledgers WHERE snapshot_id=1")]
        return {
            "batch_status": batch["status"],
            "batch_official": batch["official"],
            "snapshot_status": snap["status"],
            "ledger_states": ledger_states,
        }


def _call(fn, arg, out, key, barrier):
    barrier.wait(timeout=10)
    try:
        out[key] = ("ok", fn(arg, user=ADMIN))
    except HTTPException as exc:
        out[key] = ("http", exc.status_code, str(exc.detail))
    except Exception as exc:  # noqa: BLE001 - 竞态中的意外须显式暴露
        out[key] = ("err", repr(exc))


def test_two_paths_race_single_winner(racedb):
    before = _state()
    assert before["snapshot_status"] == "accrued"
    assert before["batch_status"] == "locked" and before["batch_official"] == 0

    out: dict = {}
    barrier = threading.Barrier(2)
    threads = [
        threading.Thread(target=_call, args=(settle_svc.promote_batch, 2, out, "promote", barrier)),
        threading.Thread(target=_call, args=(funding_svc.void_snapshot, 1, out, "void", barrier)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)

    assert set(out) == {"promote", "void"}, f"竞态未跑完: {out}"
    errors = {k: v for k, v in out.items() if v[0] == "err"}
    assert not errors, f"竞态异常: {errors}"

    winners = [k for k, v in out.items() if v[0] == "ok"]
    assert len(winners) == 1, f"争用失败测未收口：两路抢「{MUTEX_KEY}」无锁双成 {out}"
    loser = [k for k, v in out.items() if v[0] != "ok"][0]
    assert out[loser][1] == 409, f"败方须整笔拒写(409)，实际 {out[loser]}"

    after = _state()
    if winners == ["promote"]:
        assert after["batch_status"] == "official" and after["batch_official"] == 1
        assert after["snapshot_status"] != "void", "败方(void)零正式改：快照不得被作废"
        assert all(s != "void" for s in after["ledger_states"]), "败方(void)零正式改：台账不得被作废"
    else:
        assert after["snapshot_status"] == "void"
        assert after["batch_official"] == 0 and after["batch_status"] != "official", "败方(promote)零正式改：批次不得升正"

    # 败方留痕：作废企图须留争用或拒写痕
    with connect() as conn:
        actions = [r["action"] for r in conn.execute("SELECT action FROM audit_logs ORDER BY id DESC LIMIT 50")]
        leftover = conn.execute("SELECT COUNT(*) c FROM write_locks WHERE resource=?", (MUTEX_KEY,)).fetchone()["c"]
    if loser == "void":
        assert "void_rejected" in actions, "作废企图未留争用/拒写痕"
    else:
        assert "promote_rejected" in actions, "升正败方未留拒写痕"
    assert leftover == 0, "互斥锁未释放"


def test_rejection_detail_has_reconcile_and_tradeoff_segments(racedb):
    """争用核销与取舍必须分两段写进拒写痕。"""
    # 让 void 先拿锁并把官方升正挡住：这里直接构造官方在册再作废
    with connect() as conn:
        conn.execute("UPDATE settle_batches SET status='official', official=1 WHERE id=2")
        conn.execute("UPDATE settle_batches SET official=0 WHERE id=1")
        conn.commit()
    with pytest.raises(HTTPException) as ei:
        funding_svc.void_snapshot(1, user=ADMIN)
    assert ei.value.status_code == 409

    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM audit_logs WHERE action='void_rejected' ORDER BY id DESC"
        ).fetchall()
    assert rows, "拒写痕缺失"
    detail = rows[0]["detail"]
    assert "争用核销" in detail and "取舍" in detail, f"须分两段写: {detail}"
    assert "\n" in detail, f"两段应以换行分段: {detail}"
    assert "SET-0002" in detail, f"须点名官方期: {detail}"
    assert "FLG-1-001" in detail, f"须点费率行号: {detail}"
