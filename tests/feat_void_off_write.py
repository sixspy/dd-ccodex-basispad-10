"""basispad-10 · 撮合癸边复现链（起笔）：官方结算在册时 void 已计提快照。

失败测甲：void 后正式快照变成 void（accrued 被覆盖），台账被连带改 void。
本文件只走甲口径：有官方结算则 void 整笔拒写，费率正式状态零改。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("BASISPAD_TEST", "1")

import db as dbmod  # noqa: E402
from app import app  # noqa: E402


@pytest.fixture
def client(tmp_path):
    prev = dbmod.DB_PATH
    dbmod.DB_PATH = tmp_path / "feat_off_write.db"
    try:
        dbmod.init_db()
        with TestClient(app) as c:
            yield c
    finally:
        dbmod.DB_PATH = prev


def _login(client, username="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _accrued_snapshot(client, h):
    rows = client.get("/api/funding/snapshots", headers=h).json()
    cand = [r for r in rows if r["status"] == "accrued"]
    assert cand, "复现前提缺失：需要一笔已计提费率快照"
    return cand[0]


def _formal_state(client, h, sid):
    snap = [x for x in client.get("/api/funding/snapshots", headers=h).json() if x["id"] == sid][0]
    ledgers = client.get(f"/api/funding/ledgers?snapshot_id={sid}", headers=h).json()
    return {
        "snapshot_status": snap["status"],
        "ledger_statuses": [l["status"] for l in ledgers],
        "ledger_codes": [l["code"] for l in ledgers],
    }


def test_official_batch_in_register(client):
    h = _login(client)
    batches = client.get("/api/settle/batches", headers=h).json()
    assert any(b["official"] == 1 and b["status"] == "official" for b in batches)


def test_void_accrued_under_official_rejected_and_state_kept(client):
    h = _login(client)
    snap = _accrued_snapshot(client, h)
    before = _formal_state(client, h, snap["id"])
    assert before["snapshot_status"] == "accrued"
    assert before["ledger_statuses"] and all(s == "accrued" for s in before["ledger_statuses"])

    r = client.post(f"/api/funding/snapshots/{snap['id']}/void", headers=h)
    assert r.status_code == 409, f"官方期 void 须整笔拒写，实际 {r.status_code}: {r.text}"
    assert "官方" in r.json().get("detail", "")

    after = _formal_state(client, h, snap["id"])
    assert after == before, "失败测甲未收口：正式快照/台账被 void 改写"
    assert after["snapshot_status"] == "accrued"
    assert all(s == "accrued" for s in after["ledger_statuses"]), "台账须保持 accrued"


def test_rejection_trace_names_official_period_and_ledger_rows(client):
    h = _login(client)
    snap = _accrued_snapshot(client, h)
    state = _formal_state(client, h, snap["id"])

    client.post(f"/api/funding/snapshots/{snap['id']}/void", headers=h)

    logs = client.get("/api/audit?action=void_rejected&limit=100", headers=h).json()
    hits = [x for x in logs if x["action"] == "void_rejected" and str(snap["id"]) == str(x["entity_id"])]
    assert hits, "拒写痕缺失：作废企图必须留 void_rejected"
    detail = hits[0]["detail"]
    assert "official=SET-" in detail, f"交班未点名官方期: {detail}"
    assert "争用核销" in detail and "取舍" in detail, f"争用核销/取舍须分两段写: {detail}"
    for code in state["ledger_codes"]:
        assert code in detail, f"交班未点费率行号 {code}: {detail}"


def test_no_void_artifact_on_formal_rows(client):
    h = _login(client)
    snap = _accrued_snapshot(client, h)
    client.post(f"/api/funding/snapshots/{snap['id']}/void", headers=h)

    assert not any(r["status"] == "void" for r in client.get("/api/funding/snapshots", headers=h).json())
    assert not any(l["status"] == "void" for l in client.get("/api/funding/ledgers", headers=h).json())
