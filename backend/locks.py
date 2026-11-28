"""写路径资源锁。"""
from __future__ import annotations

import secrets
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import current_user
from db import connect

router = APIRouter(prefix="/api/locks", tags=["locks"])

# basispad-10 锁键：官方结算升正与费率作废两路共用，互斥单胜，败方零正式改。
VOID_MUTEX_KEY = "官方期费率作废互斥"


class LockBody(BaseModel):
    resource: str
    reason: str = ""
    ttl_sec: int = 120


def acquire_lock(conn, resource: str, holder: str, reason: str = "", ttl_sec: int = 120) -> None:
    """原子抢占。单条 upsert 避免 SELECT-then-INSERT 的双成窗口。"""
    now = time.time()
    cur = conn.execute(
        "INSERT INTO write_locks(resource,holder,reason,expires_at) VALUES(?,?,?,?)"
        " ON CONFLICT(resource) DO UPDATE SET"
        " holder=excluded.holder, reason=excluded.reason, expires_at=excluded.expires_at"
        " WHERE write_locks.holder=excluded.holder OR write_locks.expires_at < ?",
        (resource, holder, reason, now + ttl_sec, now),
    )
    if cur.rowcount == 0:
        row = conn.execute("SELECT * FROM write_locks WHERE resource=?", (resource,)).fetchone()
        who = row["holder"] if row else "unknown"
        raise HTTPException(409, f"资源锁定中: {resource} by {who}")


def release_lock(conn, resource: str, holder: str) -> None:
    conn.execute("DELETE FROM write_locks WHERE resource=? AND holder=?", (resource, holder))


def acquire_mutex(conn, username: str, reason: str, ttl_sec: int = 120) -> str:
    """抢占「官方期费率作废互斥」并立即提交，令对手即刻看到占用。

    返回本次持有令牌（username#token），供 release_lock 精确释放；同一账号
    并发两路也不得互相放行，故不能直接用 username 作 holder。
    """
    holder = f"{username}#{secrets.token_hex(6)}"
    acquire_lock(conn, VOID_MUTEX_KEY, holder, reason, ttl_sec)
    conn.commit()
    return holder


def acquire_mutex_or_reject(conn, username: str, reason: str, actor: str,
                            entity: str, entity_id, audit_fn) -> str:
    """抢占互斥；若争用失败，先落争用拒写痕再抛 409，保证败方有痕可查。

    audit_fn(conn, actor, action, entity, entity_id, detail) 为 db.audit。
    """
    try:
        return acquire_mutex(conn, username, reason)
    except HTTPException as exc:
        detail = (
            "争用核销：抢「官方期费率作废互斥」失败，本轮对手在持锁；"
            f"败方零正式改，正式区未写入。\n"
            f"取舍：择甲路径——拒写整笔（{exc.detail}），待对手落定后按新册复核。"
        )
        action = "void_rejected" if reason.startswith("void") else "promote_rejected"
        audit_fn(conn, actor, action, entity, entity_id, detail)
        conn.commit()
        raise


@router.get("")
def list_locks(user=Depends(current_user)):
    with connect() as conn:
        rows = conn.execute("SELECT * FROM write_locks ORDER BY id DESC").fetchall()
        return [dict(r) for r in rows]


@router.post("/acquire")
def api_acquire(body: LockBody, user=Depends(current_user)):
    with connect() as conn:
        acquire_lock(conn, body.resource, user["username"], body.reason, body.ttl_sec)
        conn.commit()
    return {"ok": True, "resource": body.resource, "holder": user["username"]}


@router.post("/release")
def api_release(body: LockBody, user=Depends(current_user)):
    with connect() as conn:
        release_lock(conn, body.resource, user["username"])
        conn.commit()
    return {"ok": True}
