"""basispad-10 · 撮合癸边复现链：结算页不得把影子作废当成台账已清（假绿）。

失败测乙：作废企图落库后，结算封批页按 status='accrued' 汇总得 0，把被 void 的
台账当成“已清”假绿；结算条目与费率台账分叉。甲口径下作废应整笔拒写，结算页
必须仍按正式 accrued 台账核销。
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
    dbmod.DB_PATH = tmp_path / "feat_settle_fake.db"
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


def _accrued(client, h):
    rows = [r for r in client.get("/api/funding/snapshots", headers=h).json() if r["status"] == "accrued"]
    assert rows
    return rows[0]


def test_settle_page_keeps_accrued_after_rejected_void(client):
    h = _login(client)
    snap = _accrued(client, h)
    ledgers = client.get(f"/api/funding/ledgers?snapshot_id={snap['id']}", headers=h).json()
    assert ledgers
    formal_sum = round(sum(l["payment"] for l in ledgers), 10)
    assert formal_sum != 0, "复现前提：accrued 台账支付额非零，才看得见假绿"

    r = client.post(f"/api/funding/snapshots/{snap['id']}/void", headers=h)
    assert r.status_code == 409, f"官方期作废须拒写，实际 {r.status_code}: {r.text}"

    # 结算页必须仍按正式 accrued 台账汇总，而不是把 void 当成已清
    batch = client.post("/api/settle/batches", headers=h, json={"title": "官方期封批核验"}).json()
    full = client.get(f"/api/settle/batches/{batch['id']}", headers=h).json()
    items = [i for i in full["items"] if i["sleeve_id"] == ledgers[0]["sleeve_id"] and i["instrument_id"] == ledgers[0]["instrument_id"]]
    assert items, "结算条目缺失"
    assert round(items[0]["funding_payment"], 10) == formal_sum, (
        "失败测乙未收口：结算条目与费率台账分叉（疑似把影子作废当已清假绿）"
    )
    assert full["funding_count"] >= 1, "结算页 funding_count 假绿为 0"

    # 台账/快照正式态零改
    after_ledgers = client.get(f"/api/funding/ledgers?snapshot_id={snap['id']}", headers=h).json()
    assert [l["status"] for l in after_ledgers] == [l["status"] for l in ledgers]
    assert all(l["status"] == "accrued" for l in after_ledgers)


def test_settle_preview_reconciles_cross_table(client):
    h = _login(client)
    batch = client.post("/api/settle/batches", headers=h, json={"title": "账实核销"}).json()
    full = client.get(f"/api/settle/batches/{batch['id']}", headers=h).json()

    acc = client.get("/api/funding/ledgers", headers=h).json()
    for item in full["items"]:
        expect = round(
            sum(
                l["payment"]
                for l in acc
                if l["sleeve_id"] == item["sleeve_id"]
                and l["instrument_id"] == item["instrument_id"]
                and l["status"] == "accrued"
            ),
            10,
        )
        assert round(item["funding_payment"], 10) == expect, "结算条目与正式台账不核销"

    expect_count = len(
        {
            (l["sleeve_id"], l["instrument_id"])
            for l in acc
            if l["status"] == "accrued" and l["payment"]
        }
    )
    assert full["funding_count"] == expect_count, "funding_count 与台账账实不符"
