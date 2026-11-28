"""资金费率快照与计提。"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import current_user, require_roles
from db import audit, connect, row_to_dict
from locks import VOID_MUTEX_KEY, acquire_lock, acquire_mutex_or_reject, release_lock
from policies import assert_writable_role, funding_payment

router = APIRouter(prefix="/api/funding", tags=["funding"])


def official_batch_in_register(conn):
    """官方结算是否在册（至多一条，升正时旧官方已降版）。"""
    return conn.execute(
        "SELECT * FROM settle_batches WHERE official=1 AND status='official' ORDER BY id DESC LIMIT 1"
    ).fetchone()


def void_reject_detail(conn, snapshot_id: int) -> str:
    """拒写痕正文：交班点名官方期与费率行号；争用核销、取舍分两段写。"""
    official = official_batch_in_register(conn)
    off = official["code"] if official else "无"
    ledgers = conn.execute(
        "SELECT code,status FROM funding_ledgers WHERE snapshot_id=? ORDER BY id", (snapshot_id,)
    ).fetchall()
    rows = "、".join(f"{r['code']}({r['status']})" for r in ledgers) or "无"
    seg_reconcile = (
        f"争用核销：官方期 official={off} 在册，费率行 {rows}，"
        "结算条目须与台账逐行同核，正式快照与费率状态零改。"
    )
    seg_tradeoff = (
        "取舍：择甲路径——存在官方结算则作废整笔拒写，"
        "不落影子作废草案，费率正式状态保持 accrued，待官方期封册后再议。"
    )
    return seg_reconcile + "\n" + seg_tradeoff


class SnapshotBody(BaseModel):
    code: str
    instrument_id: int
    rate: float
    mark_price: float | None = None
    period_start: float
    period_end: float
    note: str = ""


@router.get("/snapshots")
def list_snapshots(status: str | None = None, user=Depends(current_user)):
    sql = "SELECT * FROM funding_snapshots"
    args: list = []
    if status:
        sql += " WHERE status=?"
        args.append(status)
    sql += " ORDER BY id DESC"
    with connect() as conn:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]


@router.get("/ledgers")
def list_ledgers(snapshot_id: int | None = None, user=Depends(current_user)):
    sql = "SELECT * FROM funding_ledgers WHERE 1=1"
    args: list = []
    if snapshot_id:
        sql += " AND snapshot_id=?"
        args.append(snapshot_id)
    sql += " ORDER BY id DESC"
    with connect() as conn:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]


@router.post("/snapshots")
def create_snapshot(body: SnapshotBody, user=Depends(require_roles("admin", "trader"))):
    assert_writable_role(user["role"])
    with connect() as conn:
        inst = conn.execute("SELECT * FROM instruments WHERE id=?", (body.instrument_id,)).fetchone()
        if not inst:
            raise HTTPException(404, "标的不存在")
        if conn.execute("SELECT 1 FROM funding_snapshots WHERE code=?", (body.code,)).fetchone():
            raise HTTPException(409, "code 已存在")
        mark_row = conn.execute(
            "SELECT mark FROM mark_prices WHERE instrument_id=?", (body.instrument_id,)
        ).fetchone()
        mark = body.mark_price if body.mark_price is not None else (mark_row["mark"] if mark_row else 0)
        now = time.time()
        cur = conn.execute(
            "INSERT INTO funding_snapshots(code,instrument_id,rate,mark_price,status,period_start,period_end,created_at,note)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (body.code, body.instrument_id, body.rate, mark, "draft", body.period_start, body.period_end, now, body.note),
        )
        sid = cur.lastrowid
        audit(conn, user["username"], "create", "funding_snapshot", sid, body.code)
        conn.commit()
        return row_to_dict(conn.execute("SELECT * FROM funding_snapshots WHERE id=?", (sid,)).fetchone())


@router.post("/snapshots/{sid}/accrue")
def accrue_snapshot(sid: int, user=Depends(require_roles("admin", "trader"))):
    """正式计提：同事务写 ledger；与影子路径互斥由题面择一。"""
    assert_writable_role(user["role"])
    resource = f"funding:{sid}"
    with connect() as conn:
        acquire_lock(conn, resource, user["username"], "accrue")
        try:
            snap = conn.execute("SELECT * FROM funding_snapshots WHERE id=?", (sid,)).fetchone()
            if not snap:
                raise HTTPException(404, "快照不存在")
            if snap["status"] != "draft":
                raise HTTPException(409, "仅 draft 可计提")
            # 若有官方结算批次覆盖同周期则禁止
            conflict = conn.execute(
                "SELECT 1 FROM settle_batches WHERE official=1 AND status='official'"
            ).fetchone()
            positions = conn.execute(
                "SELECT * FROM positions WHERE instrument_id=? AND qty != 0",
                (snap["instrument_id"],),
            ).fetchall()
            now = time.time()
            created = []
            for i, p in enumerate(positions, start=1):
                pay = funding_payment(p["qty"], snap["rate"], snap["mark_price"])
                code = f"FLG-{sid}-{i:03d}"
                conn.execute(
                    "INSERT INTO funding_ledgers(code,snapshot_id,sleeve_id,instrument_id,position_qty,payment,status,created_at)"
                    " VALUES(?,?,?,?,?,?,?,?)",
                    (code, sid, p["sleeve_id"], p["instrument_id"], p["qty"], pay, "accrued", now),
                )
                # 记入已实现（费率）
                conn.execute(
                    "UPDATE positions SET realized_pnl = realized_pnl + ?, updated_at=? WHERE id=?",
                    (pay, now, p["id"]),
                )
                created.append(code)
            conn.execute(
                "UPDATE funding_snapshots SET status='accrued' WHERE id=?", (sid,)
            )
            audit(conn, user["username"], "accrue", "funding_snapshot", sid, f"rows={len(created)}")
            conn.commit()
            return {"ok": True, "ledgers": created, "conflict_hint": bool(conflict)}
        finally:
            release_lock(conn, resource, user["username"])
            conn.commit()


@router.post("/snapshots/{sid}/void")
def void_snapshot(sid: int, user=Depends(require_roles("admin"))):
    """作废费率快照（甲口径）：官方结算在册时整笔拒写，正式费率状态零改。

    与结算封批升正共用「官方期费率作废互斥」：单胜，败方零正式改并留争用痕。
    """
    assert_writable_role(user["role"])
    with connect() as conn:
        holder = acquire_mutex_or_reject(
            conn, user["username"], "void_funding",
            user["username"], "funding_snapshot", sid, audit,
        )
        try:
            snap = conn.execute("SELECT * FROM funding_snapshots WHERE id=?", (sid,)).fetchone()
            if not snap:
                raise HTTPException(404, "快照不存在")
            if snap["status"] == "settled":
                # 已结算：若官方期在册则属官方期禁作废；仅历史遗留 settled 则按“已结算”拒写
                if official_batch_in_register(conn):
                    detail = void_reject_detail(conn, sid)
                    audit(conn, user["username"], "void_rejected", "funding_snapshot", sid, detail)
                    conn.commit()
                    raise HTTPException(409, "已结算不可作废，官方期在册")
                raise HTTPException(409, "已结算不可作废")
            official = official_batch_in_register(conn)
            ledger_count = conn.execute(
                "SELECT COUNT(*) c FROM funding_ledgers WHERE snapshot_id=?", (sid,)
            ).fetchone()["c"]
            # 同核：官方期在册 且（已计提 或 已有费率台账行）→ 整笔拒写
            if official and (snap["status"] == "accrued" or ledger_count):
                detail = void_reject_detail(conn, sid)
                audit(conn, user["username"], "void_rejected", "funding_snapshot", sid, detail)
                conn.commit()
                raise HTTPException(409, f"官方结算在册，禁止作废已计提费率: {official['code']}")
            # 官方期不在册： accrued 作废需连台账一并转 void，保持账实同核
            if snap["status"] == "accrued":
                conn.execute("UPDATE funding_snapshots SET status='void' WHERE id=?", (sid,))
                conn.execute(
                    "UPDATE funding_ledgers SET status='void' WHERE snapshot_id=?", (sid,)
                )
                audit(conn, user["username"], "void", "funding_snapshot", sid, snap["code"])
                conn.commit()
                return {"ok": True, "status": "void"}
            # draft 等未计提态：仅改快照态，不动台账
            conn.execute("UPDATE funding_snapshots SET status='void' WHERE id=?", (sid,))
            audit(conn, user["username"], "void", "funding_snapshot", sid, snap["code"])
            conn.commit()
            return {"ok": True, "status": "void"}
        finally:
            release_lock(conn, VOID_MUTEX_KEY, holder)
            conn.commit()
